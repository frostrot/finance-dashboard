"""Authoritative documents on a throwaway database (synthetic data)."""
import pytest


@pytest.fixture
def con(tmp_path, monkeypatch):
    from finboard.core import db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    c = db.connect()
    yield c
    c.close()


def add(con, date, asset, typ, units, price, source="seed_xlsx", cls="Mutual Funds"):
    con.execute("INSERT INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (date, cls, asset, typ, units, price, units * price, "App", source, f"{source}:{date}:{asset}:{units}"))


def ledger(con, asset):
    return [(r["date"], r["type"], round(r["units"], 3)) for r in
            con.execute("SELECT date, type, units FROM trades WHERE asset=? ORDER BY date, id", (asset,))]


def row(date, units, price, side="buy", asset="FUND A"):
    return {"asset": asset, "cls": "Mutual Funds", "date": date, "side": side, "units": units, "price": price}


def test_registrar_statement_is_exact_inside_its_period(con):
    from finboard.core import authority
    add(con, "2026-01-05", "FUND A", "SIP", 100.0, 50)       # matches (units differ slightly: corrected)
    add(con, "2026-02-05", "FUND A", "SIP", 99.0, 50)        # the registrar never booked it: removed
    add(con, "2026-04-05", "FUND A", "SIP", 98.0, 50)        # after the statement period: untouched
    add(con, "2026-01-05", "FUND B", "SIP", 10.0, 10)        # listed with no transactions in the period: removed
    authority.save(con, "cas1", "cas_mf", [row("2026-01-06", 100.25, 49.88), row("2026-03-05", 97.0, 51.5)],
                   "2026-01-01", "2026-03-31", assets=["FUND A", "FUND B"])
    authority.apply_all(con)
    assert ledger(con, "FUND A") == [("2026-01-06", "SIP", 100.25), ("2026-03-05", "Buy", 97.0), ("2026-04-05", "SIP", 98.0)]
    assert ledger(con, "FUND B") == []
    before = ledger(con, "FUND A")
    authority.apply_all(con)                                  # idempotent
    assert ledger(con, "FUND A") == before


def test_exchange_alert_adds_the_missing_quantity(con):
    from finboard.core import authority
    add(con, "2026-01-05", "ACME", "Buy", 5, 100, cls="Stocks")
    authority.save(con, "nse1", "exchange", [{"asset": "ACME", "cls": "Stocks", "date": "2026-01-05", "side": "buy", "units": 8, "price": 101}])
    authority.apply_all(con)
    authority.apply_all(con)                                  # idempotent: the added fill is not added twice
    assert ledger(con, "ACME") == [("2026-01-05", "Buy", 5), ("2026-01-05", "Buy", 3)]


def test_exchange_alert_never_removes(con):
    from finboard.core import authority
    add(con, "2026-01-05", "ACME", "Buy", 5, 100, cls="Stocks")
    add(con, "2026-01-05", "ACME", "Buy", 20, 100, cls="Stocks")   # e.g. filled on the other exchange
    authority.save(con, "nse1", "exchange", [{"asset": "ACME", "cls": "Stocks", "date": "2026-01-05", "side": "buy", "units": 8, "price": 101}])
    authority.apply_all(con)
    assert ledger(con, "ACME") == [("2026-01-05", "Buy", 5), ("2026-01-05", "Buy", 20)]


def test_exchange_alert_reprices_when_quantity_agrees(con):
    from finboard.core import authority
    add(con, "2026-01-05", "ACME", "Buy", 8, 100, cls="Stocks")
    authority.save(con, "nse1", "exchange", [{"asset": "ACME", "cls": "Stocks", "date": "2026-01-05", "side": "buy", "units": 8, "price": 110}])
    authority.apply_all(con)
    assert con.execute("SELECT price FROM trades WHERE asset='ACME'").fetchone()[0] == 110


def test_same_document_under_another_name_is_stored_once(con):
    from finboard.core import authority
    rows = [row("2026-01-06", 10.0, 50)]
    authority.save(con, "export.csv", "tradebook", rows)
    authority.save(con, "abc123_export.csv", "tradebook", rows)
    assert con.execute("SELECT COUNT(*) FROM trade_documents").fetchone()[0] == 1
