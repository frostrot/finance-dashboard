"""v3 entry point (its own DB file, its own jobs; v2 code paths are untouched):

    python -m finboard.v3 migrate <old_v2.db> <new_v3.db> [--seed trades.xlsx]
    python -m finboard.v3 rebuild            facts from sources, then resolve (FINBOARD_DB = the v3 file)
    python -m finboard.v3 resolve            derived ledger from facts (one transaction)
    python -m finboard.v3 replay [sender]    re-parse captured messages, then resolve
    python -m finboard.v3 compare <old_v2.db> [<new_v3.db>] [--gate [--allow-held N]]   old vs new (counts, %); --gate exits 1
    python -m finboard.v3 verify             analytics acceptance checks (finboard.analytics.verify) on this DB
    python -m finboard.v3 gate <old_v2.db> [--allow-held N]   the cut-over gate: PASS/FAIL with reasons, exit 0/1
    python -m finboard.v3 fingerprint        ledger content hash (idempotency checks)
    python -m finboard.v3 tick|mail|sms|inbox|nightly   capture jobs against the v3 DB (see v3/jobs.py)
Jobs that rewrite facts or the ledger (migrate, rebuild, resolve, replay, inbox) hold pipeline_lock(<db>.lock) for that
DB file; capture and price fetches do not (N7)."""
import json
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        raise SystemExit(__doc__)
    job, args = argv[0], argv[1:]
    from ..core.lock import pipeline_lock
    from . import pipeline
    if job == "migrate":
        if len(args) < 2:
            raise SystemExit("usage: python -m finboard.v3 migrate <old_v2.db> <new_v3.db> [--seed trades.xlsx]")
        seed = args[args.index("--seed") + 1] if "--seed" in args else None
        from .migrate import migrate
        with pipeline_lock(args[1]):
            con, stats = migrate(args[0], args[1], seed)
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
    if job == "fingerprint":
        print(pipeline.fingerprint(pipeline.connect()))
        return
    if job == "verify":
        from ..analytics import verify
        print(json.dumps(verify.run(pipeline.connect()), default=str, indent=1))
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
    """Cut-over gate (RULINGS round 2 follow-up): compare --gate + every consistency check + alert_rollforward +
    networth_today. Known data-quality items are reported, not gated. Returns the exit status."""
    from ..analytics import verify
    from . import pipeline
    from .compare import compare, gate as compare_gate
    if not args:
        print("usage: FINBOARD_DB=<v3.db> python -m finboard.v3 gate <old_v2.db> [--allow-held N]")
        return 2
    allow = int(args[args.index("--allow-held") + 1]) if "--allow-held" in args else 0
    con = pipeline.connect()
    reasons = [f"compare: {r}" for r in compare_gate(compare(args[0], con), allow)]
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
