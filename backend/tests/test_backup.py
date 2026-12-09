"""backup / upgrade-check / restore, and the schema upgrade guard (synthetic databases only)."""
import sqlite3

import pytest

from finboard.store import backup, pipeline, schema


def _db(path):
    con = pipeline.connect(path)
    con.execute("INSERT INTO state VALUES('marker', 'one')")
    return con


def test_backup_is_one_consistent_file(tmp_path):
    db = tmp_path / "finboard.db"
    con = _db(db)
    con.execute("INSERT INTO state VALUES('uncheckpointed', 'x')")     # still in the -wal file: the copy must have it
    path, info = backup.backup(db, label="Pre Upgrade!")
    con.close()
    assert path.parent == tmp_path / "backups" and path.name.endswith("-pre-upgrade.db")
    assert info["quick_check"] == "ok" and info["user_version"] == schema.VERSION
    assert not (path.parent / (path.name + "-wal")).exists() and not list(path.parent.glob("*.part"))
    c = sqlite3.connect(path)
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert dict(c.execute("SELECT k, v FROM state WHERE k IN ('marker', 'uncheckpointed')")) == {"marker": "one", "uncheckpointed": "x"}
    with pytest.raises(SystemExit):
        backup.backup(db, dest=path)                                    # never overwrites


def test_backup_never_upgrades_the_source(tmp_path):
    db = tmp_path / "old.db"
    con = _db(db)
    con.execute("UPDATE schema_meta SET v='older' WHERE k='fingerprint'")
    con.close()
    path, _ = backup.backup(db)
    for p in (db, path):
        assert sqlite3.connect(p).execute("SELECT v FROM schema_meta WHERE k='fingerprint'").fetchone()[0] == "older"


def test_prune_keeps_newest_and_ignores_hand_made_files(tmp_path):
    tmp_path = tmp_path / "backups"
    tmp_path.mkdir()
    for name in ("finboard-20260101-000000.db", "finboard-20260201-000000-pre-x.db", "finboard-20260301-000000.db",
                 "finboard-pre-something.db", "other-20260101-000000.db"):
        (tmp_path / name).write_text("")
    (tmp_path / "finboard-20260301-000000-a.db").write_text("")         # same second, labelled: newest kept by mtime
    import os
    os.utime(tmp_path / "finboard-20260301-000000.db", (1, 1))
    gone = backup.prune(tmp_path, "finboard", keep=2, protect=tmp_path / "finboard-20260201-000000-pre-x.db")
    assert [p.name for p in gone] == ["finboard-20260101-000000.db"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["finboard-20260201-000000-pre-x.db", "finboard-20260301-000000-a.db",
                                                          "finboard-20260301-000000.db", "finboard-pre-something.db",
                                                          "other-20260101-000000.db"]
    assert [p.name for p in backup.prune(tmp_path, "finboard", keep=1)] == ["finboard-20260201-000000-pre-x.db",
                                                                            "finboard-20260301-000000.db"]


def _make_old(db):
    """A database as an earlier version left it: account has no `investor` column, the stored fingerprint is stale."""
    con = _db(db)
    con.execute("INSERT INTO account(id, key, type, name) VALUES(1, 'bank:example:1234', 'bank', 'Example Bank xx1234')")
    for (v,) in con.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall():
        con.execute(f"DROP VIEW {v}")
    con.execute("ALTER TABLE account DROP COLUMN investor")
    con.execute("UPDATE schema_meta SET v='older' WHERE k='fingerprint'")
    con.close()


def test_upgrade_check_on_an_older_database(tmp_path):
    db = tmp_path / "finboard.db"
    _make_old(db)
    ok, rep = backup.upgrade_check(db, log=lambda *a: None)
    assert ok, rep["problems"]
    assert rep["needs_upgrade"] and rep["before"]["schema"] == "older"
    con = sqlite3.connect(db)                                          # the original is only read
    assert con.execute("SELECT v FROM schema_meta WHERE k='fingerprint'").fetchone()[0] == "older"
    assert "investor" not in {r[1] for r in con.execute("PRAGMA table_info(account)")}
    assert not __import__("pathlib").Path(rep["copy"]).exists()


def test_upgrade_check_with_resolve(tmp_path):
    db = tmp_path / "finboard.db"
    _db(db).close()
    ok, rep = backup.upgrade_check(db, resolve=True, log=lambda *a: None)
    assert ok, rep["problems"]
    assert "ledger_after" in rep and rep["verify"]
    assert "UPGRADE OK" in backup.render(ok, rep)


def test_incomplete_upgrade_rolls_back(tmp_path, monkeypatch):
    """A column added to TABLES without an ADDED_COLUMNS entry: the upgrade must fail and leave the old schema."""
    db = tmp_path / "finboard.db"
    _make_old(db)
    monkeypatch.setattr(schema, "ADDED_COLUMNS", [])
    with pytest.raises(RuntimeError, match="account.investor"):
        pipeline.connect(db)
    con = sqlite3.connect(db)
    assert con.execute("SELECT v FROM schema_meta WHERE k='fingerprint'").fetchone()[0] == "older"
    ok, rep = backup.upgrade_check(db, log=lambda *a: None)
    assert not ok and "account.investor" in rep["problems"][0]


def test_restore_puts_a_backup_back(tmp_path, monkeypatch):
    db = tmp_path / "finboard.db"
    monkeypatch.setenv("FINBOARD_DB", str(db))
    con = _db(db)
    path, _ = backup.backup(db)
    con.execute("UPDATE state SET v='two' WHERE k='marker'")
    saved = backup.restore(path)                                       # while a connection is open (as the server's is)
    assert con.execute("SELECT v FROM state WHERE k='marker'").fetchone()[0] == "one"
    con.close()
    assert sqlite3.connect(saved).execute("SELECT v FROM state WHERE k='marker'").fetchone()[0] == "two"
    assert pipeline.connect(db).execute("PRAGMA quick_check").fetchone()[0] == "ok"
