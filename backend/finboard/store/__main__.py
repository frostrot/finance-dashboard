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
Checks:  doctor [--json]       can this machine run finboard? environment, config, secrets (presence), services
Secrets: secret set <gmail|cas> <account> | list | where   Keychain on macOS, else env vars / 0600 .env (core/secrets)
         verify                acceptance checks against independent truth (analytics/verify.py); exit 1 if not ready
         gate                  verify's gated checks: PASS/FAIL
         unparsed [N]          the N most common message formats no parser understood, personal details masked
         sms-audit [days]      read-only: money-like texts in Messages (default 60 days) and whether each was stored or
                               why it was skipped, masked. Needs Full Disk Access, like the SMS reader
Demo:    demo [dir] [--serve]  a fictional person's dashboard in dir (default data/demo), built through the pipeline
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
    if job == "secret":
        from ..core import secrets
        raise SystemExit(secrets.main(args))
    if job == "demo":
        from ..demo import main as demo
        return demo(args)
    from ..core.lock import pipeline_lock
    from . import pipeline
    if job == "gate":
        raise SystemExit(release_gate(args))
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
    if job == "unparsed":
        print(render_unparsed(pipeline.connect(), int(args[0]) if args else 20))
        return
    if job == "sms-audit":
        from ..core.config import load_config
        from ..core.redact import config_words
        from ..sources import sms
        try:
            private = config_words(load_config())
        except (SystemExit, OSError, ValueError):
            private = set()
        print(sms.render_audit(sms.audit(pipeline.connect(), int(args[0]) if args else 60, private=private)))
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


def render_unparsed(con, n=20):
    """Masked formats no parser understood, as text an assistant can turn into a parser and a synthetic test."""
    from ..analytics.store import unparsed_formats
    from ..core.config import load_config
    from ..core.redact import config_words
    try:
        private = config_words(load_config())
    except (SystemExit, OSError, ValueError):
        private = set()
    rows = unparsed_formats(con, private, n)
    if not rows:
        return "Every captured message was understood."
    out = ["Formats no parser understood (personal details masked: digits as 9, names/emails/UPI ids as <...>).",
           "Add a parser in backend/finboard/core/parsers/ and a synthetic test in another bank's wording (CLAUDE.md).", ""]
    for i, r in enumerate(rows, 1):
        out.append(f"#{i} {r['channel']} {r['sender']} x{r['count']} ({(r['first'] or '')[:10]} .. {(r['last'] or '')[:10]})"
                   + (f" reason={r['reason']}" if r.get("reason") else ""))
        if r["subject"]:
            out.append(f"   subject: {r['subject']}")
        out.extend("   | " + ln for ln in r["sample"].splitlines() if ln.strip())
        out.append("")
    return "\n".join(out)


KNOWN = {"networth_jumps": "instrument-to-price-feed mapping on fill days (DB, market.py)",
         "cas_pre_correction": "CAS vs ledger before correction (DB + MAIN parsers)",
         "card_cycle_identity": "card ledgers missing statement lines until the PDF re-import (DB)"}


def release_gate(args):
    """The gate (RULINGS round 2 follow-up): every verify consistency check + alert_rollforward + networth_today. Known
    data-quality items are reported, not gated. Exit status."""
    from ..analytics import verify
    from . import pipeline
    con = pipeline.connect()
    reasons = []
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
