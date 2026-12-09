"""python -m finboard demo: a fictional database built through the real pipeline, offline and reproducible."""
import socket

import pytest

from finboard import demo
from finboard.store import pipeline


@pytest.fixture
def built(tmp_path, monkeypatch):
    def offline(*a, **k):
        raise OSError("the demo must not use the network")
    monkeypatch.setattr(socket, "create_connection", offline)
    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket, "getaddrinfo", offline)
    home = tmp_path / "demo"
    return home, demo.build(home)


def test_demo_builds_a_full_ledger_through_the_parsers(built):
    home, s = built
    assert (home / "config.json").exists() and s["unparsed"] == 0 and s["violations"] == 0 and not s["materialize_error"]
    con = pipeline.connect(s["database"])
    kinds = {r[0] for r in con.execute("SELECT DISTINCT kind FROM v_ledger")}
    assert {"income", "spend", "card_payment", "investment", "transfer", "refund"} <= kinds
    assert con.execute("SELECT COUNT(*) FROM v_ledger WHERE category='Other'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM link WHERE kind='card_settlement'").fetchone()[0] >= 12
    classes = {r[0] for r in con.execute("SELECT DISTINCT asset_class FROM v_holdings")}
    assert {"Mutual Funds", "Stocks", "EPF"} <= classes
    assert con.execute("SELECT COUNT(*) FROM v_networth_daily").fetchone()[0] > 300
    assert con.execute("SELECT v FROM state WHERE k='demo'").fetchone()[0] == "1"


def test_demo_rebuild_gives_the_same_ledger(built):
    _, s = built
    con = pipeline.connect(s["database"])
    before = pipeline.fingerprint(con)
    pipeline.rebuild(con)
    assert pipeline.fingerprint(con) == before


def test_demo_has_no_personal_values(built):
    home, _ = built
    cfg = (home / "config.json").read_text()
    assert '"user": ""' in cfg and "JANE DOE" in cfg


def test_demo_never_replaces_a_real_database(tmp_path):
    home = tmp_path / "mine"
    con = pipeline.connect(home / "finboard.db")
    con.close()
    with pytest.raises(SystemExit):
        demo.build(home)


def test_setup_state_reports_demo(built, monkeypatch):
    from finboard.api import setup
    _, s = built
    monkeypatch.setattr(setup, "keychain_has", lambda *a: False)
    st = setup.setup_state(pipeline.connect(s["database"]))
    assert st["demo"] is True and st["first_run"] is False
