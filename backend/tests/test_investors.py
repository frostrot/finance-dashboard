"""Two people in one ledger: another person's mailbox feeds their own accounts, and a statement is authoritative only
for the person it belongs to (synthetic data only)."""
import datetime as dt
import json

import pytest

from finboard.store import authority, documents, pipeline, store

ME, JANE = "me@example.com", "jane@example.com"


@pytest.fixture
def con(tmp_path, monkeypatch):
    from finboard.core import config
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"primary_accounts": {"HDFC": "1234"}, "category_rules": [], "self_patterns": ["^JOHN ROE"],
                               "gmail": {"user": ME, "accounts": [{"user": JANE, "label": "family", "investor": "Jane"}]}}))
    monkeypatch.setattr(config, "CONFIG", cfg)
    c = pipeline.connect(tmp_path / "t.db")
    yield c
    c.close()


N = [0]


def mail(con, rec, mailbox):
    N[0] += 1
    ref = f"<inv{N[0]}@example.com>"
    store.capture(con, ref, "email", dt.datetime(2026, 1, 6, 12), "noreply@broker.example", "Order executed", ref, mailbox)
    raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (ref,)).fetchone()[0]
    store.store(con, rec, raw, "email", mailbox)


def seed(con, rows, key="prior"):
    """Trades already in the ledger before the documents under test: order mails that name no platform."""
    import datetime as _dt
    from finboard.store import store as _store
    for i, (d, a, t, u, p, cls) in enumerate(rows):
        ref = f"<{key}-{i}-{d}-{a}@example.com>"
        _store.capture(con, ref, "email", _dt.datetime.fromisoformat(d + "T09:00:00"), "orders@example.com", "Order", ref)
        raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (ref,)).fetchone()[0]
        _store.store(con, {"kind": "trade", "date": d, "asset_hint": a, "asset_class": cls, "type": t, "units": u,
                           "price": p, "amount": u * p, "platform": None}, raw, "email")


def holdings(con, name):
    return {r[0]: round(r[1], 3) for r in con.execute("SELECT platform, units FROM v_holdings WHERE instrument=?", (name,))}


def test_tagging_is_config_driven(con):
    from finboard.core import investors
    assert investors.names() == ["Jane"]
    assert investors.of_mailbox("family") == "Jane" and investors.of_mailbox("me") is None
    assert investors.tag("Example Broker", "Jane") == "Example Broker (Jane)"
    assert investors.tag(None, "Jane") == "Unknown (Jane)"
    assert investors.tag("Example Broker", None) == "Example Broker"
    assert investors.split("Example Broker (Jane)") == ("Example Broker", "Jane")
    assert investors.split("NPS (Protean CRA)") == ("NPS (Protean CRA)", None)       # brackets alone are not a person


def test_someone_elses_purchase_survives_my_registrar_statement(con):
    seed(con, [("2026-01-05", "FUND A", "SIP", 100.0, 50, "Mutual Funds")])
    mail(con, {"kind": "trade", "date": "2026-01-06", "asset_class": "Mutual Funds", "asset_hint": "FUND A", "type": "Buy",
               "units": 40.0, "price": 50.0, "amount": 2000.0, "platform": "Example Broker"}, "family")
    authority.save(con, "cas-me", "cas_mf", [{"asset": "FUND A", "cls": "Mutual Funds", "date": "2026-01-06", "side": "buy",
                                              "units": 100.25, "price": 49.88}], "2026-01-01", "2026-03-31", assets=["FUND A"])
    for _ in range(2):
        pipeline.resolve(con)
    assert holdings(con, "FUND A") == {None: 100.25, "Example Broker (Jane)": 40.0}
    inv = con.execute("SELECT a.investor FROM trade t JOIN account a ON a.id=t.account_id").fetchone()[0]
    assert inv == "Jane"


def test_her_registrar_statement_corrects_only_her_trades(con):
    seed(con, [("2026-01-05", "FUND A", "SIP", 100.0, 50, "Mutual Funds")])
    mail(con, {"kind": "trade", "date": "2026-01-06", "asset_class": "Mutual Funds", "asset_hint": "FUND A", "type": "Buy",
               "units": 40.0, "price": 50.0, "amount": 2000.0, "platform": "Example Broker"}, "family")
    authority.save(con, "cas-jane", "cas_mf", [{"asset": "FUND A", "cls": "Mutual Funds", "date": "2026-01-06", "side": "buy",
                                                "units": 39.9, "price": 50.12}], "2026-01-01", "2026-03-31", assets=["FUND A"],
                   investor="Jane")
    pipeline.resolve(con)
    assert holdings(con, "FUND A") == {None: 100.0, "Example Broker (Jane)": 39.9}


def test_depository_statements_complete_each_person_separately(con):
    seed(con, [("2026-01-05", "ALPHA", "Buy", 10, 100, "Stocks")])
    documents.save(con, "cas_demat", "dep-me", {"scope": "depository", "as_of": "2026-02-28", "rows": [
        {"asset": "ALPHA", "isin": "INE000A01011", "units": 10, "source": "CDSL", "broker": "Zerodha"}]}, "2026-02-28", "2026-02-28")
    documents.save(con, "cas_demat", "dep-jane", {"scope": "depository", "as_of": "2026-02-28", "investor": "Jane", "rows": [
        {"asset": "ALPHA", "isin": "INE000A01011", "units": 3, "source": "NSDL", "broker": "Upstox"}]}, "2026-02-28", "2026-02-28")
    pipeline.resolve(con)
    assert holdings(con, "ALPHA") == {"Zerodha": 10.0, "Upstox (Jane)": 3.0}
    mine = con.execute("""SELECT COUNT(*) FROM trade t LEFT JOIN account a ON a.id=t.account_id
                          WHERE t.origin='cas_adjust' AND a.investor IS NULL""").fetchone()[0]
    assert mine == 0                                       # her statement never adjusts my shares
    ok = {(r[0], r[1]) for r in con.execute("SELECT investor, ok FROM v_reconciliation")}
    assert ok == {(None, 1), ("Jane", 1)}



def test_two_statements_of_one_demat_on_one_date_count_once(con):
    """A broker's DP holding statement and the depository's CAS for the same month state the same holding."""
    seed(con, [("2026-01-05", "ALPHA", "Buy", 10, 100, "Stocks")])
    rows = lambda src: [{"asset": "ALPHA", "isin": "INE000A01011", "units": 10, "source": src, "broker": "Upstox"}]
    documents.save(con, "cas_demat", "dp-jane", {"scope": "depository", "as_of": "2026-02-28", "investor": "Jane",
                                                 "rows": rows("DP holding statement")}, "2026-02-28", "2026-02-28")
    documents.save(con, "cas_demat", "cdsl-jane", {"scope": "depository", "as_of": "2026-02-28", "investor": "Jane",
                                                   "rows": rows("CDSL UPSTOX")}, "2026-02-28", "2026-02-28")
    for _ in range(2):
        pipeline.resolve(con)
    assert holdings(con, "ALPHA") == {"Upstox (Jane)": 10.0}
    assert con.execute("SELECT COUNT(*) FROM trade WHERE origin='cas_adjust'").fetchone()[0] == 0
    assert [tuple(r) for r in con.execute("SELECT source_units, ok FROM v_reconciliation")] == [(10.0, 1)]

def test_document_owner(con, monkeypatch):
    from finboard.store.inbox import doc_investor
    assert doc_investor({"mailbox": "family"}) == "Jane"
    assert doc_investor({"mailbox": "me"}) is None
    assert doc_investor({"mailbox": "family"}, stated_email=ME) is None               # my CAS forwarded to her inbox
    assert doc_investor({"mailbox": "me"}, stated_email=JANE.upper()) == "Jane"       # her CAS forwarded to mine
    assert doc_investor({}, "Statement for jane@example.com") == "Jane"


def test_her_nps_keeps_its_platform_and_her_bank_account_is_hers(con):
    mail(con, {"kind": "nps", "pran": "110000001234", "amount": 5000.0, "date": "2026-01-06"}, "family")
    assert con.execute("SELECT platform FROM evidence").fetchone()[0] == "NPS (Protean CRA) (Jane)"
    mail(con, {"kind": "txn", "ts": "2026-01-06T10:00:00", "account": "HDFC Bank xx5678", "account_type": "bank", "direction": "debit",
               "amount": 5000, "merchant": "EXAMPLE BROKER", "core": "UPI EXAMPLE BROKER"}, "family")
    assert con.execute("SELECT investor FROM account WHERE last4='5678'").fetchone()[0] == "Jane"


def test_investor_cash_accounts_can_be_family_while_holdings_count(con):
    from finboard.core import config
    cfg = json.loads(config.CONFIG.read_text())
    cfg["accounts"] = {"owners": {"investor:Jane": "family"}}
    config.CONFIG.write_text(json.dumps(cfg))
    mail(con, {"kind": "txn", "ts": "2026-01-06T10:00:00", "account": "HDFC Bank xx5678", "account_type": "bank", "direction": "debit",
               "amount": 5000, "merchant": "EXAMPLE BROKER", "core": "UPI EXAMPLE BROKER"}, "family")
    mail(con, {"kind": "trade", "date": "2026-01-06", "asset_class": "Mutual Funds", "asset_hint": "FUND A", "type": "Buy",
               "units": 40.0, "price": 50.0, "amount": 2000.0, "platform": "Example Broker"}, "family")
    pipeline.resolve(con)
    own = {r[0]: (r[1], r[2]) for r in con.execute("SELECT name, owner, included FROM account")}
    assert own["HDFC Bank xx5678"][0] == "family"
    assert own["Example Broker (Jane)"] == ("self", 1)


def test_her_mail_claims_my_unassigned_trade_instead_of_duplicating(con):
    """A trade log may already list purchases made in the other person's name: their confirmation claims the row."""
    seed(con, [("2026-01-05", "FUND A", "SIP", 100.0, 50, "Mutual Funds"), ("2026-02-05", "FUND A", "SIP", 99.0, 50, "Mutual Funds")])
    mail(con, {"kind": "mf", "date": "2026-01-06", "fund": "FUND A", "units": 100.0, "amount": 5000.0, "nav": 50.0, "type": "SIP",
               "platform": "Example Broker", "plan": None}, "family")
    pipeline.resolve(con)
    assert holdings(con, "FUND A") == {None: 99.0, "Example Broker (Jane)": 100.0}       # claimed, not duplicated


def test_her_statement_claims_but_never_deletes_unassigned_rows(con):
    seed(con, [("2026-01-05", "FUND A", "SIP", 100.0, 50, "Mutual Funds"), ("2026-01-20", "FUND A", "SIP", 7.0, 50, "Mutual Funds")])
    authority.save(con, "cas-jane", "cas_mf", [{"asset": "FUND A", "cls": "Mutual Funds", "date": "2026-01-05", "side": "buy",
                                                "units": 100.0, "price": 50.0}], "2026-01-01", "2026-01-31", assets=["FUND A"],
                   investor="Jane")
    pipeline.resolve(con)
    assert holdings(con, "FUND A") == {"Unknown (Jane)": 100.0, None: 7.0}               # her row claimed; mine kept


def _her_dp(con, as_of, rows, key="dp-jane"):
    documents.save(con, "cas_demat", key, {"scope": "depository", "as_of": as_of, "investor": "Jane", "rows": [
        {"asset": a, "isin": i, "units": u, "source": "DP holding statement", "broker": "Example Broker"} for a, i, u in rows]},
        as_of, as_of)


def test_her_statement_claims_trade_log_rows_mine_never_list(con):
    """A trade log that also records another person's purchases: rows in an instrument only their statement shows, and
    that fit inside it, are theirs. The statement then completes the rest (here a later SIP the log missed)."""
    seed(con, [("2026-01-05", "GAMMA FUND", "SIP", 100.0, 10, "Mutual Funds"), ("2026-02-05", "GAMMA FUND", "SIP", 100.0, 10, "Mutual Funds"),
               ("2026-01-07", "ALPHA", "Buy", 5, 100, "Stocks")])
    documents.save(con, "cas_demat", "dep-me", {"scope": "depository", "as_of": "2026-02-28", "rows": [
        {"asset": "ALPHA", "isin": "INE000A01011", "units": 5, "source": "CDSL", "broker": "Zerodha"}]}, "2026-02-28", "2026-02-28")
    _her_dp(con, "2026-03-31", [("GAMMA FUND", "INF000G01GG1", 250.0), ("ALPHA", "INE000A01011", 30)])
    pipeline.resolve(con)
    assert holdings(con, "GAMMA FUND") == {"Example Broker (Jane)": 250.0}       # claimed + 50 completed, no copy left with me
    assert holdings(con, "ALPHA") == {"Zerodha": 5.0, "Example Broker (Jane)": 30.0}   # my statement lists ALPHA: mine stays


def test_rows_that_do_not_fit_her_statement_stay_mine(con):
    seed(con, [("2026-01-05", "GAMMA FUND", "SIP", 400.0, 10, "Mutual Funds")])
    _her_dp(con, "2026-03-31", [("GAMMA FUND", "INF000G01GG1", 250.0)])
    pipeline.resolve(con)
    assert holdings(con, "GAMMA FUND") == {None: 400.0, "Example Broker (Jane)": 250.0}


def test_her_demat_fund_sold_and_completed_without_a_registrar_statement(con):
    seed(con, [("2025-10-13", "DELTA FUND", "SIP", 500.0, 10, "Mutual Funds")])
    _her_dp(con, "2025-10-31", [("DELTA FUND", "INF000D01DD1", 500.0)], "dp-oct")
    _her_dp(con, "2026-11-30", [("ALPHA", "INE000A01011", 30)], "dp-nov")          # fund sold since
    pipeline.resolve(con)
    assert holdings(con, "DELTA FUND") == {}


def test_a_statement_naming_a_holding_differently_is_matched_by_isin(con):
    """One statement calls a bond by its short name, the next by the issuer's long form: same ISIN, same holding."""
    seed(con, [("2025-03-10", "EXAMPLE GOLD BOND 2025", "Buy", 10, 5000, "Gold")])
    row = lambda name: [{"asset": name, "isin": "IN0020990001", "units": 10, "source": "CDSL", "broker": "Zerodha"}]
    documents.save(con, "cas_demat", "dep-1", {"scope": "depository", "as_of": "2026-01-31",
                                               "rows": row("EXAMPLE GOLD BOND 2025")}, "2026-01-31", "2026-01-31")
    pipeline.resolve(con)
    documents.save(con, "cas_demat", "dep-2", {"scope": "depository", "as_of": "2026-02-28",
                                               "rows": row("GOVT OF INDIA#2.5% EXAMPLE GOLD BOND 2025-LOAN CODE 99999")}, "2026-02-28", "2026-02-28")
    for _ in range(2):
        pipeline.resolve(con)
    assert holdings(con, "EXAMPLE GOLD BOND 2025") == {"Zerodha": 10.0}
    assert con.execute("SELECT COUNT(*) FROM trade WHERE origin='cas_adjust'").fetchone()[0] == 0


def test_an_unmatched_statement_row_never_zeroes_a_holding_it_may_be(con):
    """A holding the ledger knows only by name is not sold off when the statement has a row nobody could match."""
    seed(con, [("2025-03-10", "EXAMPLE BOND", "Buy", 10, 5000, "Gold"), ("2025-03-10", "ALPHA", "Buy", 5, 100, "Stocks")])
    documents.save(con, "cas_demat", "dep-0", {"scope": "depository", "as_of": "2026-01-31", "rows": [
        {"asset": "ALPHA", "isin": "INE000A01011", "units": 5, "source": "CDSL", "broker": "Zerodha"},
        {"asset": "EXAMPLE BOND", "isin": None, "units": 10, "source": "CDSL", "broker": "Zerodha"}]}, "2026-01-31", "2026-01-31")
    pipeline.resolve(con)
    documents.save(con, "cas_demat", "dep-1", {"scope": "depository", "as_of": "2026-02-28", "rows": [
        {"asset": "ALPHA", "isin": "INE000A01011", "units": 5, "source": "CDSL", "broker": "Zerodha"},
        {"asset": "SOME LONG ISSUER NAME FOR A BOND", "isin": "IN0020990002", "units": 10, "source": "CDSL", "broker": "Zerodha"}]},
                   "2026-02-28", "2026-02-28")
    pipeline.resolve(con)
    assert sum(holdings(con, "EXAMPLE BOND").values()) == 10.0                 # kept (its platform stays unknown)
