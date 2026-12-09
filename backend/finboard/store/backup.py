"""Backups of the database, and a dry run of a schema upgrade on a copy.

    python -m finboard backup [--label NAME] [--to PATH] [--keep N]
    python -m finboard upgrade-check [<db>] [--resolve] [--keep-copy]
    python -m finboard restore <backup.db>

A backup is one self-contained SQLite file (no -wal/-shm beside it), taken with SQLite's online backup API: a consistent
snapshot even while the tick, the watcher or the server are writing, so no service has to stop. It never upgrades the
schema of the file it copies (it opens it with plain sqlite3, not pipeline.connect).

upgrade-check copies a database, opens the copy with this checkout's code (which applies any schema change, as the
services will on their next connect), and checks that the upgrade committed, that every column the schema declares
exists, that SQLite's integrity checks pass, and that no source, dimension or cache row was lost. With --resolve it also
rebuilds the ledger on the copy and reports the verify checks. The original file is only read.
"""
import datetime as dt
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path

from . import pipeline, schema

STAMP = re.compile(r"-(\d{8}-\d{6})(-[a-z0-9-]+)?\.db")
# layers an upgrade must never lose rows from (docs/SCHEMA.md): sources, dimensions, cache
KEPT = ["raw_message", "document", "manual_entry", "state", "snapshot", "institution", "institution_alias", "account",
        "account_alias", "instrument", "instrument_alias", "category", "merchant", "merchant_alias", "source", "price",
        "fx", "split_event"]


def default_dir(db):
    return Path(db).parent / "backups"


def _slug(label):
    return re.sub(r"[^a-z0-9]+", "-", (label or "").lower()).strip("-")


def _open_plain(path, readonly=True):
    """A connection that never creates or upgrades anything (unlike pipeline.connect)."""
    p = Path(path)
    if not p.exists():
        raise SystemExit(f"no database at {p}")
    return sqlite3.connect(f"file:{p}?mode=ro" if readonly else str(p), uri=readonly, timeout=60)


def backup(db=None, dest=None, label=None):
    """Copy `db` (default FINBOARD_DB) to `dest` (default <db dir>/backups/<name>-YYYYmmdd-HHMMSS[-label].db).
    Written to <dest>.part and renamed only after quick_check passes. Returns (path, details)."""
    src = Path(db or pipeline.db_path())
    if dest is None:
        name = f"{src.stem}-{dt.datetime.now():%Y%m%d-%H%M%S}" + (f"-{_slug(label)}" if _slug(label) else "") + ".db"
        dest = default_dir(src) / name
    dest = Path(dest)
    if dest.exists():
        raise SystemExit(f"{dest} already exists; choose another --to or --label")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    tmp.unlink(missing_ok=True)
    s = _open_plain(src)
    d = sqlite3.connect(str(tmp))
    try:
        s.backup(d)                                      # one step: the whole copy is one read transaction (a snapshot)
        d.execute("PRAGMA journal_mode=DELETE")          # self-contained: no -wal/-shm files beside the backup
        check = d.execute("PRAGMA quick_check").fetchone()[0]
        info = {"user_version": d.execute("PRAGMA user_version").fetchone()[0], "quick_check": check,
                "bytes": None, "source": str(src)}
    finally:
        d.close()
        s.close()
    if check != "ok":
        tmp.unlink(missing_ok=True)
        raise SystemExit(f"backup of {src} failed quick_check: {check}")
    tmp.rename(dest)
    info["bytes"] = dest.stat().st_size
    return dest, info


def prune(directory, stem, keep, protect=None):
    """Delete all but the newest `keep` backups that this command named (<stem>-YYYYmmdd-HHMMSS[-label].db), oldest
    first by the timestamp in the name. `protect` (the backup just made) is never deleted. Files named any other way
    (hand-made backups) are never touched. Returns the deleted paths."""
    def when(p):
        m = STAMP.fullmatch(p.name[len(stem):])
        return m and (m.group(1), p.stat().st_mtime)
    mine = sorted((p for p in Path(directory).glob(f"{stem}-*.db") if when(p)), key=when)
    gone = [p for p in (mine[:-keep] if keep > 0 else mine) if protect is None or p != Path(protect)]
    for p in gone:
        p.unlink()
    return gone


def restore(backup_file, db=None):
    """Put a backup back into `db` (default FINBOARD_DB). The current database is backed up first (label pre-restore).
    Written through SQLite's backup API into the open database under the pipeline lock, so its -wal/-shm stay
    consistent (copying a file over a WAL database is what corrupts it). Returns the pre-restore backup path."""
    from ..core.lock import pipeline_lock
    src = Path(backup_file)
    s = _open_plain(src)
    try:
        check = s.execute("PRAGMA quick_check").fetchone()[0]
        ver = s.execute("PRAGMA user_version").fetchone()[0]
    finally:
        s.close()
    if check != "ok":
        raise SystemExit(f"{src} failed quick_check ({check}); not restoring it")
    if ver != schema.VERSION:
        raise SystemExit(f"{src} has user_version {ver}, not {schema.VERSION}; import older files with `migrate`")
    dest = Path(db or pipeline.db_path())
    saved = backup(dest, label="pre-restore")[0] if dest.exists() else None
    with pipeline_lock(str(dest)):
        s, d = _open_plain(src), sqlite3.connect(str(dest), timeout=60)
        try:
            s.backup(d)
            d.execute("PRAGMA journal_mode=WAL")
        finally:
            d.close()
            s.close()
    return saved


def _counts(con):
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in sorted(tables) if not t.startswith("sqlite_")}


def _schema_fp(con):
    try:
        r = con.execute("SELECT v FROM schema_meta WHERE k='fingerprint'").fetchone()
        return r[0] if r else None
    except sqlite3.OperationalError:
        return None


def upgrade_check(db=None, resolve=False, keep_copy=False, log=print):
    """Copy `db`, upgrade the copy with this code, check it. Returns (ok, report dict). Only reads the original."""
    src = Path(db or pipeline.db_path())
    work = Path(tempfile.mkdtemp(prefix="finboard-upgrade-"))
    copy, _ = backup(src, work / "upgrade-check.db")
    problems, rep = [], {"database": str(src), "copy": str(copy)}
    try:
        with sqlite3.connect(str(copy)) as c:
            before = _counts(c)
            rep["before"] = {"user_version": c.execute("PRAGMA user_version").fetchone()[0], "schema": _schema_fp(c),
                             "foreign_key_errors": len(c.execute("PRAGMA foreign_key_check").fetchall())}
        rep["target"] = {"user_version": schema.VERSION, "schema": schema.fingerprint()}
        rep["needs_upgrade"] = rep["before"]["schema"] != rep["target"]["schema"]
        try:
            con = pipeline.connect(copy)
        except BaseException as e:                       # SystemExit included: connect refuses unknown versions
            problems.append(f"upgrade failed: {e}")
            return False, {**rep, "problems": problems}
        try:
            after = _counts(con)
            fp = _schema_fp(con)
            if fp != rep["target"]["schema"]:
                problems.append("schema fingerprint not updated (upgrade did not commit)")
            if con.execute("PRAGMA user_version").fetchone()[0] != schema.VERSION:
                problems.append("user_version not updated")
            gap = schema.missing_columns(con)
            if gap:
                problems.append("columns missing after upgrade: " + ", ".join(gap))
            ic = con.execute("PRAGMA integrity_check").fetchall()
            if [r[0] for r in ic] != ["ok"]:
                problems.append("integrity_check: " + "; ".join(r[0] for r in ic[:5]))
            fk = len(con.execute("PRAGMA foreign_key_check").fetchall())
            if fk > rep["before"]["foreign_key_errors"]:
                problems.append(f"foreign_key_check: {fk} errors (was {rep['before']['foreign_key_errors']})")
            lost = {t: (before[t], after.get(t, 0)) for t in KEPT if t in before and after.get(t, 0) < before[t]}
            if lost:
                problems.append("rows lost: " + ", ".join(f"{t} {a}->{b}" for t, (a, b) in lost.items()))
            rep["tables_added"] = sorted(set(after) - set(before))
            rep["ledger_before"] = {t: before.get(t, 0) for t in ("txn", "trade", "link")}
            if resolve:
                log("resolving the ledger on the copy (this can take a few minutes) ...")
                try:
                    pipeline.resolve(con)
                except Exception as e:
                    problems.append(f"resolve failed on the upgraded copy: {type(e).__name__}: {e}")
                else:
                    rep["ledger_after"] = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                                           for t in ("txn", "trade", "link")}
                    if any(rep["ledger_before"][t] and not rep["ledger_after"][t] for t in ("txn", "trade")):
                        problems.append("the resolved ledger is empty where it was not")
                    from ..analytics import verify
                    v = verify.run(con, save=False)
                    rep["verify"] = [(c["name"], c["pass"], c["passed"], c["failed"]) for c in v["checks"]]
        finally:
            con.close()
        rep["problems"] = problems
        return not problems, rep
    finally:
        if not keep_copy:
            shutil.rmtree(work, ignore_errors=True)


def render(ok, rep):
    b, t = rep["before"], rep["target"]
    lines = [f"database   {rep['database']}",
             f"schema     v{b['user_version']} {str(b['schema'])[:10]} -> v{t['user_version']} {t['schema'][:10]}"
             + ("" if rep.get("needs_upgrade") else "  (already current)")]
    if rep.get("tables_added"):
        lines.append("new tables " + ", ".join(rep["tables_added"]))
    if "ledger_after" in rep:
        lines.append("ledger     " + ", ".join(f"{k} {rep['ledger_before'][k]} -> {v}" for k, v in rep["ledger_after"].items()))
    for name, passed, n_ok, n_bad in rep.get("verify", []):
        lines.append(f"  verify   {name:<28} {'pass' if passed else 'FAIL'}  ({n_ok} passed, {n_bad} failed)")
    lines += [f"  problem  {p}" for p in rep.get("problems", [])]
    if "copy" in rep and Path(rep["copy"]).exists():
        lines.append(f"copy kept  {rep['copy']}")
    lines.append("UPGRADE OK" if ok else "UPGRADE FAILED (on the copy; the database itself was only read). Do not start the "
                 "services on this code: go back to the previous commit (AGENTS.md, Upgrading)")
    return "\n".join(lines)


def main(job, args):
    def opt(name, default=None):
        return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else default
    if job == "backup":
        path, info = backup(dest=opt("--to"), label=opt("--label"))
        print(f"backup {path} ({info['bytes'] / 1e6:.1f} MB, user_version {info['user_version']}, quick_check ok)")
        if opt("--keep"):
            for p in prune(path.parent, Path(info["source"]).stem, int(opt("--keep")), protect=path):
                print(f"pruned {p}")
        return 0
    if job == "restore":
        if not args:
            raise SystemExit("usage: python -m finboard restore <backup.db>  (stop the services first: scripts/uninstall-services.sh)")
        saved = restore(args[0])
        print(f"restored {args[0]} into {pipeline.db_path()}" + (f"; the previous database is saved as {saved}" if saved else ""))
        return 0
    flags = {"--resolve", "--keep-copy"}
    pos = [a for a in args if a not in flags]
    ok, rep = upgrade_check(pos[0] if pos else None, resolve="--resolve" in args, keep_copy="--keep-copy" in args)
    print(render(ok, rep))
    return 0 if ok else 1
