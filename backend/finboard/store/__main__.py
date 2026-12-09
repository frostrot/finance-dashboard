"""finboard: python -m finboard <job> [args]

Jobs (store/jobs.py):  tick | nightly | live | history | mail | sms | organize | inbox | resolve | snapshot
                       | rescan [days] | watch
Ledger:  rebuild               facts from sources (messages, documents, manual entries), then resolve
         replay [sender]       re-parse captured messages with today's parsers, then resolve
         reparse "from:x subject:y"   the same for matching captured mail
         fingerprint           ledger content hash (idempotency checks)
         balance <amount> [account]   a balance you saw in your banking app (manual entry)
Backup:  backup [--label NAME] [--to PATH] [--keep N]   consistent single-file copy into data/backups (services may run)
         upgrade-check [<db>] [--resolve]   apply this code's schema to a COPY of the database and check it
         restore <backup.db>   put a backup back (the current database is backed up first)
Checks:  doctor [--json]       can this machine run finboard? environment, config, Keychain (presence), services
         verify                acceptance checks against independent truth (analytics/verify.py); exit 1 if not ready
         gate [<old.db>]       verify's gated checks (+ old-vs-new compare when an older database is given): PASS/FAIL
Import:  migrate <old.db> <new.db>   build a database from a file of the previous (2026 v2) schema
         compare <old.db> [<new.db>] [--gate [--allow-held N]]   old vs new totals (counts and % only)
The database is FINBOARD_DB (default data/finboard.db). Jobs that rewrite facts or the ledger hold <db>.lock."""
import json
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        raise SystemExit(__doc__)
    job, args = argv[0], argv[1:]
    if job == "doctor":
        from .. import doctor
        raise SystemExit(doctor.main(args))
    if job in ("backup", "upgrade-check", "restore"):
        from . import backup
        raise SystemExit(backup.main(job, args))
    from ..core.lock import pipeline_lock
    from . import pipeline
    if job == "migrate":
        if len(args) < 2:
            raise SystemExit("usage: python -m finboard migrate <old_v2.db> <new_v3.db>")
        from .migrate import migrate
        with pipeline_lock(args[1]):
            con, stats = migrate(args[0], args[1])
        print(json.dumps(stats, default=str)[:4000])
        return
    if job == "compare":
        from .compare import compare, gate, render
        pos = [a for a in args if not a.startswith("--")]
        allow = int(args[args.index("--allow-held") + 1]) if "--allow-held" in args else 0
        if "--allow-held" in args:
            pos = [a for a in pos if a != str(allow)]
        con = pipeline.connect(pos[1] if len(pos) > 1 else None)
        d = compare(pos[0], con)
        print(render(d))
        if "--gate" in args:
            bad = gate(d, allow)
            print("GATE:", "pass" if not bad else "FAIL: " + "; ".join(bad))
            raise SystemExit(1 if bad else 0)
        return
    if job == "gate":
        raise SystemExit(cutover_gate(args))
    if job == "balance":
        if not args:
            raise SystemExit("usage: python -m finboard balance <amount> [account label, e.g. 'HDFC Bank xx1234']")
        from ..core.config import load_config
        from .documents import manual_balance
        acct = args[1] if len(args) > 1 else next((f"{b} Bank xx{n}" for b, n in (load_config().get("primary_accounts") or {}).items()), None)
        if not acct:
            raise SystemExit("name the account (config.json has no primary_accounts)")
        with pipeline_lock(str(pipeline.db_path())):
            con = pipeline.connect()
            with pipeline.transaction(con):
                manual_balance(con, acct, float(args[0]))
            pipeline.resolve(con)
        print(f"recorded {acct} = {args[0]}")
        return
    if job == "fingerprint":
        print(pipeline.fingerprint(pipeline.connect()))
        return
    if job == "verify":
        from ..analytics import verify
        raise SystemExit(verify.main(args))
    if job == "reparse":
        from ..sources import gmail
        with pipeline_lock(str(pipeline.db_path())):
            print("reparse ->", json.dumps(gmail.reparse(pipeline.connect(), " ".join(args)), default=str)[:3000])
        return
    if job in ("rebuild", "resolve", "replay"):
        with pipeline_lock(str(pipeline.db_path())):
            con = pipeline.connect()
            out = {"rebuild": pipeline.rebuild, "resolve": pipeline.resolve,
                   "replay": lambda c: pipeline.replay(c, args[0] if args else None)}[job](con)
        print(job, "->", json.dumps(out, default=str)[:3000])
        return
    from . import jobs
    jobs.run(job, args)


KNOWN = {"networth_jumps": "instrument-to-price-feed mapping on fill days (DB, market.py)",
         "cas_pre_correction": "CAS vs ledger before correction (DB + MAIN parsers)",
         "card_cycle_identity": "card ledgers missing statement lines until the PDF re-import (DB)"}


def cutover_gate(args):
    """The gate (RULINGS round 2 follow-up): every verify consistency check + alert_rollforward + networth_today, and
    compare --gate when an older database is given. Known data-quality items are reported, not gated. Exit status."""
    from ..analytics import verify
    from . import pipeline
    from .compare import compare, gate as compare_gate
    allow = int(args[args.index("--allow-held") + 1]) if "--allow-held" in args else 0
    old = [a for a in args if not a.startswith("--") and a != str(allow)]
    con = pipeline.connect()
    reasons = [f"compare: {r}" for r in compare_gate(compare(old[0], con), allow)] if old else []
    v = verify.run(con, save=False)
    for c in v["checks"]:
        gated = c["kind"] == "consistency" or c["name"] in ("alert_rollforward", "networth_today")
        line = f"{c['name']:<28} {'pass' if c['pass'] else 'FAIL'}  ({c['passed']} passed, {c['failed']} failed, {c.get('skipped', 0)} skipped)"
        if gated:
            print("  gate   ", line)
            if not c["pass"]:
                reasons.append(f"verify: {c['name']}")
        else:
            print("  known  ", line, "-", KNOWN.get(c["name"], "reported on Health"))
    print("PASS" if not reasons else "FAIL: " + "; ".join(reasons))
    return 0 if not reasons else 1


if __name__ == "__main__":
    main()
