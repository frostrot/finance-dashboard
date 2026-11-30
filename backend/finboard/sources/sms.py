"""Bank/broker SMS from the Messages app (iPhone 'Text Message Forwarding' syncs them to this Mac).

Reads ~/Library/Messages/chat.db read-only. Needs Full Disk Access for the Python binary that launchd runs.
SMS go through the same parsers as email; a transaction reported by both channels is stored once."""
import datetime as dt
import re
import sqlite3
from pathlib import Path

from ..core import parsers
from ..core.db import get_state, set_state
from ..core.ingest import store

CHAT_DB = Path.home() / "Library" / "Messages" / "chat.db"
APPLE_EPOCH = 978307200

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
MONEYISH = re.compile(r"(?:INR|Rs\.?|₹)\s?[\d,]+.*\b(?:debited|credited|spent|sent|received|paid|withdrawn|deposited)\b|"
                      r"\b(?:debited|credited|spent)\b.*(?:INR|Rs\.?|₹)\s?[\d,]+", re.I | re.S)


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


def run(con):
    if not CHAT_DB.exists():
        return "no Messages database"
    try:
        sc = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True, timeout=10)
        sc.execute("SELECT 1 FROM message LIMIT 1")
    except sqlite3.Error as e:
        return f"no access ({e}): grant Full Disk Access to the Python binary, see README"
    last = int(get_state(con, "sms_last_rowid", 0) or 0)
    rows = sc.execute("""SELECT m.ROWID, m.text, m.attributedBody, m.date, h.id FROM message m
                         JOIN handle h ON h.ROWID = m.handle_id
                         WHERE m.ROWID > ? AND m.is_from_me = 0 ORDER BY m.ROWID""", (last,)).fetchall()
    stats = {"scanned": 0}
    maxid = last
    for rowid, text, ab, date, handle in rows:
        maxid = max(maxid, rowid)
        sender = next((s for pat, s in SENDERS if re.search(pat, handle or "", re.I)), None)
        body = text or decode_attributed(ab)
        if not sender and body and MONEYISH.search(body) and re.match(r"^[A-Z]{2}-|^[A-Z0-9]{6}(-[A-Z])?$", handle or ""):
            # an unknown business sender writing about money: route it by the bank it names
            bank = parsers.detect_bank(handle, body[:200])
            sender = f"alerts@{bank.lower().replace(' ', '')}.unknown" if bank else f"unknown@{handle}"
        if not sender:
            continue
        if not body or re.search(r"\bOTP\b|one time password|verification code", body, re.I):
            continue
        stats["scanned"] += 1
        secs = date / 1e9 if date > 1e12 else date            # ns since 2001 on modern macOS
        received = dt.datetime.fromtimestamp(secs + APPLE_EPOCH)
        try:
            recs = parsers.parse_alert(sender, "", body, received) or parsers.parse_invest(sender, "", body, received)
        except Exception:
            recs = []
        for r in recs:
            k = store(con, r, source="sms", source_ref=f"sms:{rowid}", mailbox="sms")
            stats[k] = stats.get(k, 0) + 1
        if not recs and re.search(r"(?:INR|Rs\.?|₹)\s?[\d,]+", body) and not parsers.SMS_NOISE.search(body) and "NACH" not in body:
            con.execute("INSERT OR IGNORE INTO unparsed(source_ref,received,sender,subject,snippet,reason,mailbox) VALUES(?,?,?,?,?,?,?)",
                        (f"sms:{rowid}", received.isoformat(), handle, "(SMS)", body[:500], "no parser matched", "sms"))
            stats["unparsed"] = stats.get("unparsed", 0) + 1
        if stats["scanned"] % 500 == 0:
            set_state(con, "sms_last_rowid", maxid)
            con.commit()
    set_state(con, "sms_last_rowid", maxid)
    set_state(con, "sms_last_sync", dt.datetime.now().isoformat(timespec="seconds"))
    con.commit()
    sc.close()
    from ..core.ingest import reconcile_nach
    stats["nach_filled"] = reconcile_nach(con)
    from .statements import reapply_bank_statements
    reapply_bank_statements(con)
    from . import tradebook
    tradebook.reapply_all(con)
    from ..core.ingest import infer_sip_trades
    infer_sip_trades(con)
    from ..core.ingest import epf_trades
    epf_trades(con)
    from ..core.ingest import apply_confirmed_balances
    apply_confirmed_balances(con)
    if stats.get("evidence"):
        from ..core import reconcile
        stats["reconcile"] = reconcile.run(con)
    return stats
