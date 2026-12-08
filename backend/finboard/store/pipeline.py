"""Pipeline: connect, resolve (one transaction), rebuild, replay.

    capture/process  store/store.py        raw message -> raw_message + facts
    documents        store/documents.py    parsed document -> document + facts
    resolve          here               facts -> ledger (txn, trade, sources, links), in ONE transaction with a
                                        SAVEPOINT per step; bumps state.ledger_version in the same transaction, so a
                                        reader (WAL) sees the whole previous ledger or the whole new one, never a mix
    rebuild          here               facts re-created from sources (raw_message, document, manual_entry), then resolve
"""
import contextlib
import datetime as dt
import os
import sqlite3
from pathlib import Path

from . import ids, schema


def db_path():
    from ..core.config import DATA
    return Path(os.environ.get("FINBOARD_DB") or DATA / "finboard.db")


def connect(path=None, create=True):
    """Open (and create/upgrade) the database. Autocommit mode: writers group work with `transaction()`."""
    p = Path(path or db_path())
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=60, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=60000")
    ver = con.execute("PRAGMA user_version").fetchone()[0]
    if ver not in (0, schema.VERSION) or (ver == 0 and con.execute("SELECT 1 FROM sqlite_master WHERE name='txns'").fetchone()):
        con.close()
        raise SystemExit(f"{p} is not a finboard database (user_version={ver}); an older-schema file is imported with `python -m finboard migrate <old> <new>`")
    if create:
        schema.create(con)
    return con


@contextlib.contextmanager
def transaction(con):
    """BEGIN IMMEDIATE ... COMMIT (rollback on error). Nested use becomes a SAVEPOINT."""
    if con.in_transaction:
        name = f"sp{id(object())}"
        con.execute(f"SAVEPOINT {name}")
        try:
            yield con
        except BaseException:
            con.execute(f"ROLLBACK TO {name}")
            con.execute(f"RELEASE {name}")
            raise
        con.execute(f"RELEASE {name}")
        return
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
    except BaseException:
        con.execute("ROLLBACK")
        raise
    con.execute("COMMIT")


def get_state(con, k, default=None):
    r = con.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
    return r[0] if r else default


def set_state(con, k, v):
    con.execute("INSERT INTO state(k, v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


def ledger_version(con):
    r = con.execute("SELECT v FROM state WHERE k='ledger_version'").fetchone()
    return int(r[0]) if r else 0


ACCOUNT_REFS = ["txn_fact", "nach", "balance", "card_notice", "valuation", "holding_snapshot", "mandate", "document",
                "manual_entry", "recurring_stream"]


def merge_account(con, keep, drop):
    """One real account seen under two identities (e.g. config gives two cards one display name): fold `drop` into
    `keep` everywhere (facts, documents, ledger, aliases)."""
    for t in ACCOUNT_REFS + ["main.txn", "main.trade", "main.card_cycle"]:
        con.execute(f"UPDATE {t} SET account_id=? WHERE account_id=?", (keep, drop))
    con.execute("UPDATE account_alias SET account_id=? WHERE account_id=?", (keep, drop))
    con.execute("DELETE FROM account WHERE id=?", (drop,))


def apply_account_config(con):
    """config.json accounts: names (display names), owners ('family'), confirmed (account keys), household (count family
    accounts in totals). Owners and confirmations match the full account key, an alias or the display name, never a
    bare last4 (last4s collide across banks)."""
    from . import entities as E
    c = E.cfg()
    acc = c.get("accounts") or {}
    owners = {k: v for k, v in (acc.get("owners") or {}).items() if not k.startswith("_")}
    confirmed = set(acc.get("confirmed") or [])
    household = bool(c.get("household", False))
    primary = {(E.inst_slug(b), str(l4)) for b, l4 in (c.get("primary_accounts") or {}).items()}
    # accounts that config names alike are one account
    groups = {}
    for a in con.execute("SELECT id, name FROM account WHERE type IN ('bank','card','wallet') ORDER BY id").fetchall():
        groups.setdefault(a["name"], []).append(a["id"])
    merged = 0
    for name, aids in groups.items():
        for d in aids[1:]:
            merge_account(con, aids[0], d)
            merged += 1
    for a in con.execute("SELECT * FROM account").fetchall():
        aliases = [r[0] for r in con.execute("SELECT alias FROM account_alias WHERE account_id=?", (a["id"],))]
        refs = [a["key"], a["name"], *aliases]
        if a["investor"] and a["type"] in ("bank", "card", "wallet"):    # "investor:<name>": all of that person's cash accounts
            refs.append(f"investor:{a['investor']}")
        owner = next((owners[k] for k in refs if k in owners), "self")
        owner = owner if owner in ("self", "family") else "self"
        islug = (a["key"].split(":") + ["", ""])[1]
        evidence = con.execute("""SELECT EXISTS (SELECT 1 FROM document WHERE account_id=:a) OR EXISTS (SELECT 1 FROM card_notice WHERE account_id=:a)
                                  OR EXISTS (SELECT 1 FROM balance WHERE account_id=:a AND kind IN ('statement','manual'))""", {"a": a["id"]}).fetchone()[0]
        msgs = con.execute("""SELECT COUNT(DISTINCT raw_message_id), COUNT(DISTINCT substr(ts,1,7)) FROM txn_fact WHERE account_id=?""", (a["id"],)).fetchone()
        ok = (a["type"] not in ("bank", "card", "wallet") or evidence or any(k in confirmed or k in owners for k in refs)
              or (islug, a["last4"] or "") in primary
              or (a["last4"] and "?" not in a["last4"] and msgs[0] >= 3 and msgs[1] >= 2))
        status = "confirmed" if ok else "unconfirmed"
        con.execute("UPDATE account SET owner=?, status=?, included=? WHERE id=?",
                    (owner, status, int(bool(ok) and (owner == "self" or household)), a["id"]))
    return {"merged": merged, "unconfirmed": con.execute("SELECT COUNT(*) FROM account WHERE status='unconfirmed'").fetchone()[0]}


def resolve(con):
    """Everything derived, in dependency order, inside one transaction (a SAVEPOINT per step). The new ledger is built
    in TEMP shadow tables and upserted into the real ones by uid (store/sync.py): unchanged rows are not rewritten, and
    ledger_version only moves when something changed. Returns stats per step."""
    import inspect
    from . import authority, cards, cash, entities, invest, links, sync
    from .documents import apply_manual
    out = {}
    ids.reset()
    with transaction(con):
        req = con.execute("SELECT v FROM state WHERE k='resolve_requested'").fetchone()

        def step(name, fn):
            with transaction(con):                          # SAVEPOINT
                out[name] = fn()
        sync.shadow(con)
        try:
            con.execute("UPDATE evidence SET status=NULL, note=NULL, instrument_id=NULL")
            step("accounts", lambda: apply_account_config(con))
            step("categories", lambda: entities.apply_category_config(con))
            step("manual", lambda: apply_manual(con))
            step("cash", lambda: cash.build(con))
            step("uids", lambda: cash.assign_uids(con))
            step("card_cycles", lambda: cards.build(con))
            step("alert_trades", lambda: invest.alert_trades(con))
            step("evidence", lambda: invest.evidence(con))
            step("documents", lambda: len(authority.apply_all(con)))
            step("depository", lambda: invest.depository(con))
            step("classify", lambda: cash.classify(con))
            step("broker_deposits", lambda: cash.broker_deposits(con))
            step("sip", lambda: invest.infer_sip(con))
            step("epf", lambda: invest.epf(con))
            step("confirmed_balances", lambda: invest.confirmed_balances(con))
            step("bank_rules", lambda: invest.bank_rules(con))
            step("ppf", lambda: invest.ppf_deposits(con))
            step("platforms", lambda: invest.platform_evidence(con))
            step("links", lambda: links.build(con))
            step("price_factors", lambda: __import__("finboard.store.market", fromlist=["x"]).calibrate_feeds(con))
            out["sync"], since, changed = sync.apply(con)
            if out["price_factors"]["changed"]:         # valuations move with the calibration: recompute the series
                changed, since = changed or 1, None
        finally:
            sync.drop(con)
        out["changed_since"] = since
        step("violations", lambda: con.execute("SELECT COUNT(*) FROM v_kind_violations").fetchone()[0])
        if changed or ledger_version(con) == 0:
            con.execute("INSERT INTO state(k, v) VALUES('ledger_changed_since', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (since or "",))
            try:                                            # analytics-owned derived tables, same transaction (C24)
                from ..analytics import materialize
            except ImportError:
                materialize = None
            if materialize is not None and hasattr(materialize, "run"):
                kw = {"since": since} if "since" in inspect.signature(materialize.run).parameters else {}
                try:                                        # its own SAVEPOINT: a failure there never blocks the ledger
                    step("materialize", lambda: materialize.run(con, **kw))
                except Exception as e:
                    out["materialize_error"] = f"{type(e).__name__}: {e}"[:300]
            v = ledger_version(con) + 1
            con.execute("INSERT INTO state(k, v) VALUES('ledger_version', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(v),))
        con.execute("INSERT INTO state(k, v) VALUES('ledger_resolved_at', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                    (dt.datetime.now().isoformat(timespec="seconds"),))
        if req:                     # a request (e.g. a new category rule) made before this resolve began is now served
            con.execute("DELETE FROM state WHERE k='resolve_requested' AND v=?", (req[0],))
            out["served_request"] = req[0]
        out["ledger_version"] = ledger_version(con)
    return out


def rebuild(con):
    """Facts from sources (documents, then every raw message through today's parsers), then resolve."""
    from . import documents, store
    with transaction(con):
        for t in schema.FACTS:
            con.execute(f"DELETE FROM {t}")
        documents.expand_all(con)
        stats = store.replay(con)
    stats["resolve"] = resolve(con)
    return stats


def replay(con, sender_like=None, subject_like=None, channel=None):
    """Re-process captured messages (all, or a filtered subset) with today's parsers, then resolve."""
    from . import store
    where, args = ["1=1"], []
    for col, val in (("sender", sender_like), ("subject", subject_like), ("channel", channel)):
        if val:
            where.append(f"{col} LIKE ?")
            args.append(f"%{val}%")
    with transaction(con):
        stats = store.replay(con, " AND ".join(where), tuple(args))
    stats["resolve"] = resolve(con)
    return stats


def fingerprint(con):
    """Content hash of the ledger (for idempotency checks): two equal fingerprints = identical ledgers."""
    import hashlib
    h = hashlib.sha1()
    for t, order in (("txn", "id"), ("trade", "id"), ("txn_source", "txn_id, source_id, role"),
                     ("trade_source", "trade_id, source_id, role"), ("link", "kind, txn_id, other_txn_id, trade_id")):
        cols = [r[1] for r in con.execute(f"PRAGMA table_info({t})") if r[1] != "id" or t != "link"]
        for r in con.execute(f"SELECT {', '.join(cols)} FROM {t} ORDER BY {order}"):
            h.update(repr(tuple(r)).encode())
    return h.hexdigest()
