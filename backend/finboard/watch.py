"""Near-real-time ingestion: new SMS within seconds, new Gmail within ~30 seconds.

    python -m finboard watch          (launchd agent com.finboard.watch, always on)

Cheap change checks only: the highest message ROWID in the Messages database (read-only) and Gmail's UIDNEXT for
All Mail over one kept-open IMAP connection per mailbox. When something is new it captures it (no lock: capture only
appends messages and per-message facts, atomically) and asks for a resolve, which runs under the per-database lock and
is coalesced: at most one per 30 s plus one at the end of a burst. A resolve requested by the API (a new category rule)
is served the same way. The 5-minute tick stays as the fallback.
"""
import datetime as dt
import imaplib
import re
import sqlite3
import sys
import time
import traceback

from .store.pipeline import connect, get_state

SMS_EVERY, MAIL_EVERY = 3, 30


def log(*a):
    print(dt.datetime.now().isoformat(timespec="seconds"), *a, flush=True)


def _record(con, job, detail):
    con.execute("INSERT INTO runs(job,started,finished,ok,detail) VALUES(?,?,?,?,?)",
                (job, dt.datetime.now().isoformat(timespec="seconds"), dt.datetime.now().isoformat(timespec="seconds"), 1,
                 str(detail)[:4000]))
    con.commit()


def sms_pending(con):
    from .sources.sms import CHAT_DB
    try:
        sc = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True, timeout=5)
        top = sc.execute("SELECT MAX(ROWID) FROM message WHERE is_from_me = 0").fetchone()[0] or 0
        sc.close()
    except sqlite3.Error:
        return False                                  # no Full Disk Access / locked: the tick reports it
    last = int(get_state(con, "sms_last_rowid", 0) or 0)
    return top != last                                # new messages, or a chat.db rebuild (ROWIDs restarted lower)


class MailWatch:
    """Keeps one IMAP connection per mailbox and answers 'is there mail newer than what was synced?'."""

    def __init__(self):
        self.conns = {}

    def _conn(self, box):
        from .sources.gmail import KEYCHAIN_SERVICE, secret
        M = self.conns.get(box["user"])
        if M is None:
            pw = secret(KEYCHAIN_SERVICE, box["user"])
            if not pw:
                return None
            M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=60)
            M.login(box["user"], pw)
            self.conns[box["user"]] = M
        return M

    def pending(self, con):
        from .sources.gmail import mailboxes
        for box in mailboxes():
            try:
                M = self._conn(box)
                if M is None:
                    continue
                typ, data = M.status('"[Gmail]/All Mail"', "(UIDNEXT)")
                nxt = int(re.search(rb"UIDNEXT (\d+)", data[0]).group(1))
            except Exception:
                self.conns.pop(box["user"], None)     # dropped connection: reconnect next round
                continue
            if nxt - 1 > int(get_state(con, f"gmail_last_uid:{box['user']}", 0) or 0):
                return True
        return False


def run_forever():
    from .sources import gmail, organize, sms
    from .store.jobs import Coalescer, watch_requests
    resolve = Coalescer()
    watch_requests(resolve)
    mail = MailWatch()
    last_mail = 0.0
    log("watching SMS every", SMS_EVERY, "s and Gmail every", MAIL_EVERY, "s")
    while True:
        con = connect()
        try:
            did = {}
            if sms_pending(con):
                did["sms"] = sms.run(con)
            if time.monotonic() - last_mail >= MAIL_EVERY:
                last_mail = time.monotonic()
                if mail.pending(con):
                    did["mail"] = gmail.run(con)
                    did["organize"] = organize.run(con)
            changed = any(isinstance(v, dict) and any(isinstance(x, dict) and (x.get("seen") or x.get("labelled"))
                                                      or (k == "scanned" and x) for k, x in v.items()) for v in did.values())
            if changed:                               # a personal SMS or a non-finance mail only moves the cursor
                did["resolve"] = resolve()
                _record(con, "watch", did)
                log("ingested", did)
        except Exception:
            log("error\n" + traceback.format_exc())
        finally:
            con.close()
        time.sleep(SMS_EVERY)


if __name__ == "__main__":
    sys.exit(run_forever())
