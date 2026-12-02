"""Pipeline entry point.  python -m finboard <job>   (run from backend/, or after `pip install -e backend`)

jobs:
  seed      import a trade-log spreadsheet: python -m finboard seed [path.xlsx] (idempotent)
  live      refresh latest prices for held assets           (launchd: every 5 min)
  mail      pull + parse new Gmail messages                 (launchd: every 15 min)
  inbox     parse files dropped in data/inbox (CAS/statements)
  history   backfill full price history                     (launchd: daily)
  snapshot  record today's net worth
  resolve   derive the ledger from stored facts (statements, tradebooks, matching); idempotent
  reparse   re-run current parsers over captured mail, no download: python -m finboard reparse "from:wazirx.com"
  replay    re-run current parsers over ALL captured mail and SMS
  rescan    re-classify the last N days of Gmail, label + capture what was missed: python -m finboard rescan 90
  tick      live + mail + sms + organize + inbox + resolve + snapshot  (what the scheduler runs)
  nightly   history + tick
  watch     real-time: new SMS within seconds, new Gmail within ~30 s (launchd: always on; tick stays as fallback)
"""
import datetime as dt
import sys
import traceback

from .analytics.legacy_v2 import portfolio   # TEMPORARY v2 analytics until cut-over (RULINGS C11)

from .sources import prices

from .sources import importer as seed
from .core.db import connect


def _log(con, job, ok, detail, started):
    con.execute("INSERT INTO runs(job,started,finished,ok,detail) VALUES(?,?,?,?,?)",
                (job, started, dt.datetime.now().isoformat(timespec="seconds"), int(ok), str(detail)[:4000]))
    con.execute("DELETE FROM runs WHERE id NOT IN (SELECT id FROM runs ORDER BY id DESC LIMIT 2000)")
    con.commit()


# jobs that read-modify-write the ledger. Not "live"/"history": they are network-bound (up to minutes) and only upsert
# independent price rows, so holding the lock would stall the real-time watcher for nothing.
INGEST = {"mail", "inbox", "reparse", "sms", "organize", "rescan", "resolve", "replay", "seed", "snapshot"}


def job(name):
    if name in INGEST:                       # shared with the real-time watcher: one writer at a time
        from .core.lock import pipeline_lock
        with pipeline_lock():
            return _job(name)
    return _job(name)


def _job(name):
    con = connect()
    started = dt.datetime.now().isoformat(timespec="seconds")
    try:
        if name == "seed":
            detail = seed.run(sys.argv[2] if len(sys.argv) > 2 else None)
        elif name == "live":
            detail = prices.refresh_live(con) or "ok"
        elif name == "history":
            detail = prices.backfill_history(con) or "ok"
        elif name == "mail":
            from .sources import gmail
            detail = gmail.run(con)
        elif name == "inbox":
            from .sources import inbox
            detail = inbox.run(con)
        elif name == "reparse":
            from .sources import gmail
            detail = gmail.reparse(con, sys.argv[2] if len(sys.argv) > 2 else sys.exit("usage: python -m finboard reparse '<gmail query>'"))
        elif name == "sms":
            from .sources import sms
            detail = sms.run(con)
        elif name == "organize":
            from .sources import organize
            detail = organize.run(con)
        elif name == "rescan":
            from .sources import gmail, organize
            days = int(sys.argv[2]) if len(sys.argv) > 2 else 30
            detail = {"organize": organize.rescan(con, days), "mail": gmail.rescan(con, days)}
        elif name == "resolve":
            from .pipeline import resolve
            detail = resolve(con)
        elif name == "replay":
            from .pipeline import replay
            detail = replay(con)
        elif name == "snapshot":
            s = portfolio.snapshot(con)
            detail = f"net worth {s['net_worth']:,.0f}"
        else:
            raise SystemExit(__doc__)
        _log(con, name, True, detail, started)
        print(name, "->", detail)
    except SystemExit:
        raise
    except Exception:
        tb = traceback.format_exc()
        _log(con, name, False, tb, started)
        print(name, "FAILED\n", tb, file=sys.stderr)


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "tick"
    if name == "watch":
        from .watch import run_forever
        return run_forever()
    plan = {"tick": ["live", "mail", "sms", "organize", "inbox", "resolve", "snapshot"],
            "nightly": ["history", "live", "mail", "sms", "organize", "inbox", "resolve", "snapshot"]}.get(name, [name])
    for j in plan:
        job(j)


if __name__ == "__main__":
    main()
