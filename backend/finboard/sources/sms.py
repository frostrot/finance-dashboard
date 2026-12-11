"""Bank/broker SMS from the Messages app (iPhone 'Text Message Forwarding' syncs them to this Mac).

Reads ~/Library/Messages/chat.db read-only. Needs Full Disk Access for the Python binary that launchd runs.
SMS go through the same parsers as email; a transaction reported by both channels is stored once."""
import datetime as dt
import re
import sqlite3
from pathlib import Path

from ..core import parsers
from ..store.pipeline import get_state, set_state

CHAT_DB = Path.home() / "Library" / "Messages" / "chat.db"
APPLE_EPOCH = 978307200
CONTENT_RESCAN = "v1"          # bump when the SMS classifier widens, to re-judge past messages once

# DLT sender headers look like 'AX-AXISBK-S', 'JD-ICICIT', 'VM-IDFCFB'. Map to the email-sender keys the parsers know.
SENDERS = [
    (r"AXISBK|AXISB|AxisBk", "alerts@axisbank.com"),
    (r"DCBBNK|DCBANK", "alerts@dcb.bank.in"),
    (r"SBMBNK|SBMBK", "alerts@sbmbank.co.in"),
    (r"UTIAMC", "noreply@utimf.com"),
    (r"NSESMS", "noise@nse"),
    (r"MOAMCL", "noreply@motilaloswal.com"),
    (r"PTNNPS", "cra-alerts@nsdl.co.in"),
    (r"EPFOHO|EPFIND", "epfo@epfindia.gov.in"),
    (r"ICICIT|ICICIB|ICICI", "alerts@icicibank.com"),
    (r"IDFCFB|IDFCBK|IDFC", "noreply@idfcfirstbank.com"),
    (r"CDSL", "services@cdslindia.co.in"),
    (r"NSESMS", "nse@nse.co.in"),
    (r"NSDL|NPSCRA|PROTEN", "cra-alerts@nsdl.co.in"),
    (r"ZERODH|ZRODHA", "noreply@zerodha.com"),
    (r"GROWW", "noreply@groww.in"),
    (r"CAMS", "donotreply@camsonline.com"),
    (r"KFIN|KARVY", "mfs@kfintech.com"),
    (r"LIQUI", "noreply@liquiloans.com"),
    (r"INDMNY|INDMON", "transactions@indmoney.com"),
    (r"CDXIND|COINDX", "support@coindcx.com"),
    # other banks (DLT headers); the parsers pick the bank from the sender, so a plausible address is enough
    (r"HDFCBK|HDFCBN|HDFC", "alerts@hdfcbank.net"), (r"SBIINB|SBIPSG|ATMSBI|CBSSBI|SBIUPI|SBICRD|SBICARD|SBMSMS", "alerts@sbi.co.in"),
    (r"KOTAKB|KOTAK|KMBL", "alerts@kotak.com"), (r"YESBNK|YESBK", "alerts@yesbank.in"), (r"INDUSB|INDUSIND", "alerts@indusind.com"),
    (r"BOBTXN|BOBSMS|BARODA", "alerts@bankofbaroda.com"), (r"PNBSMS|PNBBNK", "alerts@pnb.co.in"), (r"CANBNK|CANARA", "alerts@canarabank.com"),
    (r"UNIONB|UBINBK", "alerts@unionbankofindia.com"), (r"FEDBNK|FEDERL", "alerts@federalbank.co.in"), (r"RBLBNK|RBLCRD", "alerts@rblbank.com"),
    (r"AUBANK|AUSFBL", "alerts@aubank.in"), (r"SCBANK|STANCB", "alerts@sc.com"), (r"HSBCIN|HSBC", "alerts@hsbc.co.in"),
    (r"CITIBK|CITI", "alerts@citi.com"), (r"AMEXIN|AMEX", "alerts@americanexpress.com"), (r"ONECRD|ONECARD", "alerts@onecard.com"),
    (r"UPSTOX", "noreply@upstox.com"), (r"ANGELB|ANGEL", "noreply@angelone.in"), (r"DHANHQ|DHAN", "noreply@dhan.co"),
    (r"PAYTMB|PYTMBK", "alerts@paytmbank.com"), (r"JUPITR|FEDJUP", "alerts@federalbank.co.in"),
]


def decode_attributed(blob):
    """Extract the plain string from an NSAttributedString typedstream blob."""
    if not blob:
        return None
    try:
        b = blob.split(b"NSString", 1)[1]
        b = b[b.index(b"+") + 1:]
        n = b[0]
        if n == 0x81:
            n, b = int.from_bytes(b[1:3], "little"), b[3:]
        elif n == 0x82:
            n, b = int.from_bytes(b[1:4], "little"), b[4:]
        else:
            b = b[1:]
        return b[:n].decode("utf-8", errors="ignore")
    except Exception:
        return None


def _when(date):
    """Messages date (ns or s since 2001, UTC) -> naive 'YYYY-MM-DDTHH:MM:SS' in the institution time zone."""
    from ..core.config import institution_tz
    secs = date / 1e9 if date > 1e12 else date            # ns since 2001 on modern macOS
    return dt.datetime.fromtimestamp(secs + APPLE_EPOCH, tz=institution_tz()).replace(tzinfo=None, microsecond=0)


def _ref(guid, rowid):
    """Stable identity: the Messages GUID survives chat.db rebuilds and new Macs; ROWID does not (kept as fallback)."""
    return f"sms:{guid}" if guid else f"sms:{rowid}"


def _known(con, rowid, received, body):
    """Already captured under a legacy ROWID ref or after a cursor reset? Always requires the same text: after a
    chat.db rebuild ROWIDs restart, so a legacy 'sms:<rowid>' ref alone may belong to a different, older message."""
    return bool(con.execute("SELECT 1 FROM raw_message WHERE channel='sms' AND body=? AND (ref=? OR substr(received,1,19)=?)",
                            (body, f"sms:{rowid}", received.isoformat(timespec="seconds"))).fetchone())


def _sender(handle, text, ab):
    """(parser sender key, body) for a business sender writing about money, else (None, None). Personal chats are skipped.
    Whether an SMS counts is decided by its content (core.mailclass.is_finance_sms); SENDERS only says which
    institution a known DLT header belongs to. Unknown headers are routed by the bank or broker they name."""
    from ..core import mailclass
    body = text or decode_attributed(ab)
    if not body or not mailclass.is_finance_sms(handle, body):
        return None, None
    sender = next((s for pat, s in SENDERS if re.search(pat, handle or "", re.I)), None)
    if not sender:
        hdr = mailclass.sender_header_words(mailclass.sms_header(handle))
        inst = parsers.detect_bank(hdr, body[:300]) or parsers.broker_name(hdr, body[:300])
        # display name carries the institution so every parser's sender match works ("Acme Bank <...>")
        sender = f"{inst} <sms@{handle.lower()}.sms>" if inst else f"<sms@{handle.lower()}.sms>"
    return sender, body


def run(con):
    if not CHAT_DB.exists():
        return "no Messages database"
    try:
        sc = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True, timeout=10)
        sc.execute("SELECT 1 FROM message LIMIT 1")
    except sqlite3.Error as e:
        return f"no access ({e}): grant Full Disk Access to the Python binary, see README"
    last = int(get_state(con, "sms_last_rowid", 0) or 0)
    top = sc.execute("SELECT MAX(ROWID) FROM message").fetchone()[0] or 0
    if last and top < last:
        # chat.db was rebuilt (restore, new Mac, iCloud resync): ROWIDs restarted. Rescan everything; GUID refs and the
        # content check in _known() keep it free of duplicates.
        set_state(con, "sms_cursor_reset", f"{dt.datetime.now().isoformat(timespec='seconds')} cursor {last} > max {top}")
        last = 0
    rows = sc.execute("""SELECT m.ROWID, m.text, m.attributedBody, m.date, h.id, m.guid FROM message m
                         JOIN handle h ON h.ROWID = m.handle_id
                         WHERE m.ROWID > ? AND m.is_from_me = 0 ORDER BY m.ROWID""", (last,)).fetchall()
    from ..store.store import capture, process
    stats = {"scanned": 0}
    if last and get_state(con, "sms_content_rescan") != CONTENT_RESCAN:
        # one-time per classifier version: re-judge every past SMS, so messages an older filter dropped are captured.
        # capture() is keyed by rowid, so messages already stored are untouched.
        for rowid, text, ab, date, handle, guid in sc.execute("""SELECT m.ROWID, m.text, m.attributedBody, m.date, h.id, m.guid FROM message m
                                 JOIN handle h ON h.ROWID = m.handle_id WHERE m.ROWID <= ? AND m.is_from_me = 0""", (last,)).fetchall():
            sender, body = _sender(handle, text, ab)
            if sender and not _known(con, rowid, _when(date), body) and capture(con, _ref(guid, rowid), "sms", _when(date), sender, "", body, "sms"):
                stats["rescanned"] = stats.get("rescanned", 0) + 1
                for k, v in process(con, _ref(guid, rowid), "sms", _when(date), sender, "", body, "sms").items():
                    stats[k] = stats.get(k, 0) + v
        set_state(con, "sms_content_rescan", CONTENT_RESCAN)
        con.commit()
    maxid = last
    for rowid, text, ab, date, handle, guid in rows:
        maxid = max(maxid, rowid)
        sender, body = _sender(handle, text, ab)
        if not sender:
            continue
        stats["scanned"] += 1
        received = _when(date)
        ref = _ref(guid, rowid)
        if not _known(con, rowid, received, body) and capture(con, ref, "sms", received, sender, "", body, "sms"):
            for k, v in process(con, ref, "sms", received, sender, "", body, "sms").items():
                stats[k] = stats.get(k, 0) + v
        if stats["scanned"] % 500 == 0:
            set_state(con, "sms_last_rowid", maxid)
            con.commit()
    set_state(con, "sms_last_rowid", maxid)
    set_state(con, "sms_last_sync", dt.datetime.now().isoformat(timespec="seconds"))
    con.commit()
    sc.close()
    return stats


def _handle_kind(handle):
    h = (handle or "").strip()
    if "@" in h:
        return "<address handle>"
    if h.startswith("+") or h.isdigit():
        return "<phone number>"
    return "<other handle>"


def audit(con, days=60, sc=None, private=()):
    """Read-only check of the reader: every message received in the last `days` days that looks like money (an amount
    or a masked account number), and whether finboard stored it, would store it now, or why it skips it. Messages
    from people are counted only when they carry both an amount and a masked number, and are never shown unmasked."""
    from ..core import mailclass
    from ..core.redact import mask, template
    own = sc is None
    if own:
        if not CHAT_DB.exists():
            raise SystemExit("no Messages database on this Mac")
        try:
            sc = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True, timeout=10)
            sc.execute("SELECT 1 FROM message LIMIT 1")
        except sqlite3.Error as e:
            raise SystemExit(f"cannot read the Messages database ({e}): run this from an app that has Full Disk Access")
    since = (dt.datetime.now(dt.timezone.utc).timestamp() - APPLE_EPOCH - days * 86400) * 1e9
    rows = sc.execute("""SELECT m.ROWID, m.text, m.attributedBody, m.date, h.id, m.guid FROM message m
                         LEFT JOIN handle h ON h.ROWID = m.handle_id
                         WHERE m.is_from_me = 0 AND m.date >= ? ORDER BY m.ROWID""", (since,)).fetchall()
    cursor = int(get_state(con, "sms_last_rowid", 0) or 0)
    groups, totals = {}, {"messages": len(rows)}
    for rowid, text, ab, date, handle, guid in rows:
        body = text or decode_attributed(ab)
        reason = mailclass.sms_skip_reason(handle, body)
        if reason == "no text" and ab:
            reason = "text not decodable"
        money = bool(body) and (mailclass.AMOUNT.search(body) or mailclass.MASKED.search(body))
        if reason == "person" and not (body and mailclass.AMOUNT.search(body) and mailclass.MASKED.search(body)):
            continue
        if reason not in ("no text", "text not decodable") and not money:
            continue
        received = _when(date)
        stored = bool(con.execute("SELECT 1 FROM raw_message WHERE ref IN (?, ?)", (_ref(guid, rowid), f"sms:{rowid}")).fetchone()) \
            or bool(body and _known(con, rowid, received, body))
        if stored:
            verdict = "stored"
        elif reason is None:
            verdict = "MISSED: finance, not stored" + (" (beyond the reader's cursor)" if rowid > cursor else "")
        else:
            verdict = f"skipped: {reason}"
        totals[verdict] = totals.get(verdict, 0) + 1
        header = mailclass.sms_header(handle) or _handle_kind(handle)
        sample = mask(body or "", private)[:300]
        key = (verdict, header, template(body or "", private)[:120])
        g = groups.setdefault(key, {"verdict": verdict, "sender": header, "count": 0, "first": received, "last": received,
                                    "sample": sample})
        g["count"] += 1
        g["first"], g["last"] = min(g["first"], received), max(g["last"], received)
    if own:
        sc.close()
    order = lambda g: (g["verdict"] == "stored", not g["verdict"].startswith("MISSED"), -g["count"], g["sender"])
    return {"days": days, "totals": totals, "groups": sorted(groups.values(), key=order)}


def render_audit(res):
    t = res["totals"]
    out = [f"Messages received in the last {res['days']} days: {t.pop('messages')}. Money-like ones by outcome:"]
    out += [f"  {k}: {v}" for k, v in sorted(t.items(), key=lambda kv: (kv[0] == "stored", kv[0]))] or ["  none"]
    out += ["", "Not stored (personal details masked: digits as 9):"]
    shown = [g for g in res["groups"] if g["verdict"] != "stored"]
    for g in shown:
        out.append(f"- {g['verdict']} | {g['sender']} x{g['count']} ({g['first']:%Y-%m-%d} .. {g['last']:%Y-%m-%d})")
        out.extend("    | " + ln for ln in g["sample"].splitlines() if ln.strip())
    if not shown:
        out.append("  none: every money-like message was stored")
    return "\n".join(out)
