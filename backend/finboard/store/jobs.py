"""Jobs (python -m finboard <job>), each logged in `runs`.

    live      latest prices for held instruments       history   full price history
    mail      Gmail capture + process                  sms       Messages capture + process
    organize  Gmail labels                             inbox     documents (store/inbox.py)
    resolve   derived ledger (one transaction)         snapshot  today's valuation (analytics.materialize)
    verify    acceptance checks (analytics.verify)     seed      import a trade-log spreadsheet [path.xlsx]
    rescan    re-classify the last N days of Gmail     watch     real-time SMS/Gmail (finboard/watch.py)
    tick      live mail sms organize inbox resolve snapshot
    nightly   history + tick + verify
Only jobs that rewrite facts or the ledger (inbox, resolve, seed) hold pipeline_lock(<db>.lock); capture writes each
message atomically and price fetches are network-bound, so neither blocks the watcher (N7)."""
import contextlib
import datetime as dt
import traceback

PLANS = {"tick": ["live", "mail", "sms", "organize", "inbox", "resolve", "snapshot"],
         "nightly": ["history", "live", "mail", "sms", "organize", "inbox", "resolve", "snapshot", "verify"]}


def _log(con, job, ok, detail, started):
    con.execute("INSERT INTO runs(job, started, finished, ok, detail) VALUES(?,?,?,?,?)",
                (job, started, dt.datetime.now().isoformat(timespec="seconds"), int(ok), str(detail)[:4000]))
    con.execute("DELETE FROM runs WHERE id NOT IN (SELECT id FROM runs ORDER BY id DESC LIMIT 2000)")


def one(con, name):
    from . import inbox, pipeline, prices
    if name == "live":
        return prices.refresh_live(con) or "ok"
    if name == "history":
        return prices.backfill(con) or "ok"
    if name in ("mail", "sms", "organize"):
        from ..sources import gmail, organize, sms
        return {"mail": gmail.run, "sms": sms.run, "organize": organize.run}[name](con)
    if name == "seed":
        from ..sources import importer
        return importer.run(con, ARGS[0] if ARGS else None)
    if name == "rescan":
        from ..sources import gmail, organize
        days = int(ARGS[0]) if ARGS else 30
        return {"organize": organize.rescan(con, days), "mail": gmail.rescan(con, days)}
    if name == "inbox":
        return inbox.run(con)
    if name == "resolve":
        return pipeline.resolve(con)
    if name == "snapshot":
        try:
            from ..analytics import materialize
        except ImportError:
            return "skipped: analytics.materialize not available"
        fn = getattr(materialize, "snapshot", None)
        return fn(con) if fn else "skipped"
    if name == "verify":
        from ..analytics import verify
        return verify.run(con)
    raise SystemExit(__doc__)


LOCKED = {"inbox", "resolve", "seed"}     # read-modify-write of facts/ledger. Capture (mail, sms, organize) only appends raw messages
                                 # and per-message facts atomically, and live/history are network-bound: no lock (N7)
COALESCE_S = 30


def _db():
    from .pipeline import db_path
    return str(db_path())


class Coalescer:
    """At most one resolve per COALESCE_S seconds, plus one at the end of a burst (N7)."""

    def __init__(self, every=COALESCE_S):
        import threading
        self.every, self.last, self.pending, self.timer = every, 0.0, False, None
        self.mu = threading.Lock()

    def _run(self):
        import time
        from ..core.lock import pipeline_lock
        from .pipeline import connect, resolve
        with self.mu:
            self.pending, self.last, self.timer = False, time.monotonic(), None
        with pipeline_lock(_db()):
            con = connect()
            try:
                out = resolve(con)
                _log(con, "resolve", True, {k: out.get(k) for k in ("ledger_version", "changed_since")}, "")
            finally:
                con.close()

    def __call__(self, con=None):
        import threading
        import time
        with self.mu:
            wait = self.last + self.every - time.monotonic()
            if wait > 0:
                self.pending = True
                if self.timer is None:
                    self.timer = threading.Timer(wait, self._trailing)
                    self.timer.daemon = True
                    self.timer.start()
                return "coalesced"
        self._run()
        return "resolved"

    def _trailing(self):
        if self.pending:
            self._run()
        else:
            with self.mu:
                self.timer = None


def resolve_requested(con):
    return con.execute("SELECT 1 FROM state WHERE k='resolve_requested'").fetchone() is not None


def watch_requests(co, every=3.0, path=None, stop=None):
    """POST /api/rules/category sets state resolve_requested; serve it through the same coalesced, locked resolve
    (resolve clears the flag in its own transaction)."""
    import threading
    import time
    from .pipeline import connect

    stop = stop or threading.Event()

    def loop():
        while not stop.is_set():
            try:
                con = connect(path)
                try:
                    if resolve_requested(con):
                        co()
                finally:
                    con.close()
            except Exception:
                pass
            stop.wait(every)
    t = threading.Thread(target=loop, daemon=True, name="resolve-requests")
    t.start()
    return t


ARGS = []


def run(job, args=()):
    from ..core.lock import pipeline_lock
    from .pipeline import connect
    if job == "watch":
        from ..watch import run_forever
        return run_forever()
    ARGS[:] = list(args)
    for name in PLANS.get(job, [job]):
        lock = pipeline_lock(_db()) if name in LOCKED else contextlib.nullcontext()
        with lock:
            con = connect()
            started = dt.datetime.now().isoformat(timespec="seconds")
            try:
                detail = one(con, name)
                _log(con, name, True, detail, started)
                print(name, "->", str(detail)[:500])
            except SystemExit:
                raise
            except Exception:
                tb = traceback.format_exc()
                _log(con, name, False, tb, started)
                print(name, "FAILED\n", tb)
            finally:
                con.close()
