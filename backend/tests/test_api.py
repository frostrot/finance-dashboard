"""HTTP contract (docs/API.md, api/schemas.py) on a synthetic schema-v3 database: every response is validated
against its pydantic model, plus filters, errors, security and SPA serving."""
import json

import pytest

import synthetic
from synthetic import TODAY, months_ago


@pytest.fixture
def db(tmp_path):
    from finboard.core import config
    config.CONFIG.write_text(json.dumps({"category_rules": [], "target_allocation": {"Mutual Funds": 0.6, "Cash": 0.4},
                                         "monthly_budget": {"Groceries": 2500}}))
    con = synthetic.build(tmp_path / "s.db")
    yield con
    con.close()


@pytest.fixture
def client(db, monkeypatch):
    from flask.testing import FlaskClient
    from finboard.analytics import materialize
    from finboard.api import server
    materialize.run(db)
    db.execute("INSERT INTO state(k, v) VALUES ('ledger_version', '7')")
    db.commit()
    monkeypatch.setattr(server, "connect", lambda: db)
    monkeypatch.delenv("FIN_PORT", raising=False)

    class LoopbackClient(FlaskClient):           # requests arrive as the browser on this machine sends them
        def open(self, *args, **kw):
            kw.setdefault("base_url", "http://127.0.0.1:8765")
            return super().open(*args, **kw)

    monkeypatch.setattr(server.app, "test_client_class", LoopbackClient)
    monkeypatch.setitem(server.app.config, "VALIDATE_RESPONSES", True)      # every response must match api/schemas.py
    server._cache.clear()
    yield server.app.test_client()
    server._cache.clear()


ENDPOINTS = ["/api/health", "/api/version", "/api/meta", "/api/overview", "/api/networth",
             "/api/networth/history", "/api/networth/history?step=month", "/api/networth/moves",
             "/api/networth/yearly", "/api/networth/yearly?basis=fy", "/api/cashflow",
             "/api/cashflow?period=6m&compare=prev&split=category", "/api/spending", "/api/spending?compare=prev,yoy,avg",
             "/api/income", "/api/txns", "/api/txns?facets=0", "/api/txns/1", "/api/investments",
             "/api/investments?group_by=platform", "/api/investments?group_by=instrument",
             "/api/investments/holding?instrument=INE000000001", "/api/investments/contributions", "/api/investments/sips",
             "/api/investments/allocation", "/api/investments/tax", "/api/recurring", "/api/accounts", "/api/liabilities",
             "/api/review/uncategorised", "/api/system", "/api/overview?include_family=1"]


@pytest.mark.parametrize("url", ENDPOINTS)
def test_every_endpoint_matches_its_schema(client, url):
    r = client.get(url)
    assert r.status_code == 200 and r.is_json, r.data[:300]


def test_schema_rejects_drift():
    from pydantic import ValidationError
    from finboard.api import schemas
    with pytest.raises(ValidationError):
        schemas.validate("Version", {"ledger_version": "1", "feeds": {}, "oldest_feed": None, "oldest_feed_at": None,
                                     "generated": "x", "surprise": 1})


def test_typescript_is_generated_for_every_model():
    from finboard.api import schemas
    ts = schemas.typescript()
    for name in schemas.MODELS:
        assert f"export interface {name} " in ts
    assert "  from: string;" in ts and "  class: string;" in ts


def test_version_and_freshness(client, db):
    import datetime as dt
    v = client.get("/api/version").json
    assert v["ledger_version"] == "7" and v["oldest_feed"] == "mail"                   # never reported -> oldest
    assert all(f["lag"] is None and f["late"] for f in v["feeds"].values())
    now = dt.datetime.now()
    db.execute("INSERT INTO state(k, v) VALUES ('gmail_last_sync', ?), ('sms_last_sync', ?)",
               ((now - dt.timedelta(minutes=10)).isoformat(timespec="seconds"), (now - dt.timedelta(minutes=5)).isoformat(timespec="seconds")))
    db.execute("INSERT INTO runs(job, started, finished, ok) VALUES ('live', ?, ?, 1)",
               ((now - dt.timedelta(days=4)).isoformat(timespec="seconds"),) * 2)
    v = client.get("/api/version").json
    # compared as datetimes and relative to each feed's cadence: 4-day-old prices are the worst, fresh mail is fine
    assert v["oldest_feed"] == "prices" and v["feeds"]["prices"]["late"] and not v["feeds"]["mail"]["late"]
    assert client.get("/api/system").json["sms_cursor_reset"] is None


def test_overview_shape(client):
    o = client.get("/api/overview").json
    ids = {m["id"] for m in o["metrics"]}
    assert {"net_worth", "savings_rate_12m", "burn", "runway_months", "emergency_cover", "categorised_share"} <= ids
    assert o["net_worth"]["value"] == next(m["value"] for m in o["metrics"] if m["id"] == "net_worth")
    assert o["this_month"]["month"] == TODAY.strftime("%Y-%m") and len(o["series"]) == 13
    assert any(a["kind"] == "card_due" for a in o["attention"])
    assert o["net_worth"]["investments_30d_ago"] is not None                           # from networth_daily


def test_spending_tree_and_drilldown(client):
    r = client.get("/api/spending?period=last_month&compare=prev,avg&levels=category,merchant&top=3").json
    assert r["levels"] == ["category", "merchant"] and r["tree"]["value"] == 31349
    assert {"prev", "avg"} <= set(r["tree"]["compare"]) and r["period"]["partial"] is False
    assert client.get("/api/spending?period=last_month&account_type=card").json["tree"]["value"] == 649 + 3000 + 1200 - 500
    full = client.get("/api/spending?period=last_month").json["tree"]
    ess = next(g for g in full["children"] if g["label"] == "Essentials")
    groc = next(c for c in ess["children"] if c["label"] == "Groceries")
    assert groc["budget"] == 2500
    shop = groc["children"][0]
    q = client.get("/api/txns", query_string={**shop["filters"], "kind": "spend"}).json
    assert q["debit"] == shop["value"] and q["total"] == shop["count"]                 # node -> exactly its rows
    q = client.get("/api/txns", query_string={**ess["filters"], "kind": "spend"}).json
    assert q["debit"] == ess["value"]


def test_income_tree(client):
    t = client.get("/api/income?period=last_month").json["tree"]
    assert t["value"] == 100000 and t["children"][0]["label"] == "Earned"


def test_cashflow_compare_and_split(client):
    r = client.get("/api/cashflow?period=3m&compare=yoy&split=group&top=2").json
    assert len(r["series"]) == 3 and r["compare"]["mode"] == "yoy"
    assert r["split"]["keys"][-1]["key"] == "others" and len(r["split"]["rows"]) == 3
    assert r["totals"]["income"] == sum(x["income"] for x in r["series"])


def test_txns_filters_facets_and_detail(client):
    r = client.get("/api/txns?kind=spend&rail=upi&month=" + months_ago(1, 1).strftime("%Y-%m")).json
    assert r["total"] == 2 and r["debit"] == 27000
    assert {f["label"] for f in r["facets"]["group"]} >= {"Essentials", "Unclassified"}
    assert {f["key"] for f in r["facets"]["rail"]} >= {"upi", "card"}                  # own filter ignored in its facet
    row = r["rows"][0]
    assert row["account"]["key"] == "bank:axis:9999" and row["rail"] == {"key": "upi", "label": "UPI"}
    acct = client.get("/api/txns?account=card:example:1234&facets=0&limit=1000").json
    assert acct["total"] > 0 and all(x["account"]["key"] == "card:example:1234" for x in acct["rows"])
    page = client.get("/api/txns?limit=2&offset=1&sort=amount&dir=asc&facets=0").json
    assert len(page["rows"]) == 2 and "facets" not in page and page["rows"][0]["amount"] <= page["rows"][1]["amount"]
    d = client.get(f"/api/txns/{row['id']}").json
    assert d["txn"]["id"] == row["id"] and d["sources"][0]["role"] == "primary"
    assert client.get("/api/txns/99999").status_code == 404


def test_investments_endpoints(client):
    inv = client.get("/api/investments?group_by=instrument").json
    assert {r["key"] for r in inv["rows"]} == {"INF000000001", "INE000000001", "EPF:EPF"}
    h = client.get("/api/investments/holding?instrument=INE000000001").json
    assert h["lots"][0]["units"] == 5 and h["trades"][0]["type"] == "Sell"
    assert client.get("/api/investments/allocation").json["band"] == 0.05
    c = client.get("/api/investments/contributions?period=6m").json
    assert len(c["rows"]) == 6 and c["materialized"] is True
    nw = client.get("/api/networth").json
    assert nw["label"] == "Net worth" and nw["xirr_basis"]
    hist = client.get("/api/networth/history?step=month").json
    assert hist["materialized"] and hist["points"][-1]["date"] == TODAY.isoformat()
    assert hist["points"][-1]["value"] == pytest.approx(client.get("/api/investments").json["total"]["value"])


def test_recurring_and_liabilities(client):
    r = client.get("/api/recurring?days=40").json
    assert r["materialized"] and r["summary"]["active"] >= 3 and r["upcoming"]
    assert all(s["status"] == "active" for s in client.get("/api/recurring?status=active").json["streams"])
    lb = client.get("/api/liabilities").json
    assert lb["cards"][0]["due_date"] and lb["cards"][0]["limit"] == 100000            # limit from the statement


def test_system_reports_coverage_and_verify(client, db):
    from finboard.analytics import verify
    verify.run(db)
    s = client.get("/api/system").json
    assert s["verify"]["checks"] and s["link_coverage"] and s["ledger"]["version"] == "7"
    assert any(m["status"] == "missing" for m in s["months"])


def test_bad_parameters_are_400(client):
    for url in ("/api/spending?period=fortnight", "/api/spending?levels=colour", "/api/spending?compare=never",
                "/api/txns?min=abc", "/api/txns?sort=nope", "/api/txns?limit=x", "/api/investments?group_by=planet",
                "/api/cashflow?split=planet", "/api/investments/holding", "/api/cashflow?from=2026-02-01&to=2026-01-01",
                "/api/networth/history?step=hour", "/api/recurring?status=sleeping"):
        r = client.get(url)
        assert r.status_code == 400 and "error" in r.json, url
    assert client.get("/api/investments/holding?instrument=NOPE").status_code == 404
    assert client.get("/api/nope").status_code == 404


def test_spa_fallback_and_assets(client, tmp_path, monkeypatch):
    from finboard.api import server
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>")
    (dist / "assets" / "app-abc.js").write_text("console.log(1)")
    monkeypatch.setattr(server, "DIST", dist)
    assert b"id=root" in client.get("/investments/Stocks").data
    a = client.get("/assets/app-abc.js")
    assert a.status_code == 200 and "immutable" in a.headers["Cache-Control"]


# ---------------------------------------------------------------- security (RULINGS C22)
@pytest.mark.parametrize("host", ["localhost.attacker.example", "evil.example:8765", "127.0.0.1:9999", "localhost", "10.0.0.5:8765"])
def test_foreign_host_headers_are_rejected(client, host):
    r = client.get("/api/health", headers={"Host": host})
    assert r.status_code == 400 and r.json["error"] == "forbidden host"


def test_loopback_hosts_allowed_and_no_cors(client):
    for host in ("127.0.0.1:8765", "localhost:8765"):
        r = client.get("/api/health", headers={"Host": host, "Origin": "http://localhost.attacker.example"})
        assert r.status_code == 200 and "Access-Control-Allow-Origin" not in r.headers


# ---------------------------------------------------------------- schema check (RULINGS C5)
def test_incomplete_schema_is_503_with_missing_list(client, tmp_path, monkeypatch):
    import sqlite3
    from finboard.api import server
    bare = sqlite3.connect(tmp_path / "bare.db", check_same_thread=False)
    bare.row_factory = sqlite3.Row
    monkeypatch.setattr(server, "connect", lambda: bare)
    r = client.get("/api/overview")
    assert r.status_code == 503 and "v_ledger" in r.json["missing"]
    assert client.get("/api/health").status_code == 200


def test_every_store_function_runs_on_a_fresh_v3_db(tmp_path):
    """C5: the store contract holds on a freshly created schema (no rows)."""
    import sqlite3
    from finboard.analytics import store
    from finboard.store import schema
    con = sqlite3.connect(tmp_path / "fresh.db")
    con.row_factory = sqlite3.Row
    schema.create(con)
    assert store.missing(con) == []
    for fn in (store.txns, store.trades, store.price_rows, store.valuations, store.reconciliation, store.balances_latest,
               store.card_cycles, store.link_coverage, store.kind_violations, store.month_coverage, store.snapshots,
               store.networth_daily, store.recurring_streams, store.health, store.feed_state):
        fn(con)


def test_unmaterialised_db_still_answers(client, db):
    db.execute("DELETE FROM recurring_member")
    db.execute("DELETE FROM recurring_stream")
    db.execute("DELETE FROM networth_daily")
    r = client.get("/api/recurring").json
    assert r["materialized"] is False and r["streams"]
    assert client.get("/api/networth/history").json["materialized"] is False



def test_moves_against_yesterdays_snapshot(client, db):
    import datetime as dt
    from finboard.analytics import store
    assert client.get("/api/networth/moves").json["available"] is False
    yday = (TODAY - dt.timedelta(days=1)).isoformat()
    store.write_snapshot(db, yday, {"net_worth": 1000.0, "investments": 900.0, "invested": 800.0, "cash": 300.0,
                                    "card_due": 200.0, "xirr": None, "classes": {"Mutual Funds": 600.0, "Stocks": 300.0}})
    db.execute("INSERT OR REPLACE INTO price(instrument_id, date, price) VALUES (2, ?, 810)", (TODAY.isoformat(),))
    db.commit()
    from finboard.api import server
    server._cache.clear()
    m = client.get("/api/networth/moves").json
    assert m["available"] and m["base_date"] == yday
    assert abs(sum(m["buckets"].values()) - m["change"]) < 1e-6
    assert [r["instrument"]["label"] for r in m["rows"]] == ["EXAMPLE"] and m["rows"][0]["market"] == 5 * 10
    assert m["note"]                                       # an old-format baseline says its prices are reconstructed

# ---------------------------------------------------------------- goals and the rule write (round 2)
def test_fire_endpoint(client, db):
    from finboard.core import config
    r = client.get("/api/goals/fire")
    assert r.status_code == 200 and r.json["configured"] is False
    assert r.json["setup"]["snippet"]["analytics"]["goals"]["fire"]["monthly_passive_income"]
    cfg = json.loads(config.CONFIG.read_text())
    cfg["analytics"] = {"goals": {"fire": {"monthly_passive_income": 500000}}}
    config.CONFIG.write_text(json.dumps(cfg))
    g = client.get("/api/goals/fire").json
    assert g["configured"] is True and round(g["target_corpus_today"] / 1e7, 2) == 17.14 and g["assumptions"] and g["projection"]


ORIGIN = {"Origin": "http://127.0.0.1:8765"}


def test_rule_write_rejects_cross_site_requests(client):
    form = client.post("/api/rules/category", data={"merchant_id": "1", "category": "Groceries"}, headers=ORIGIN)
    assert form.status_code == 415                                              # an HTML form POST (CSRF)
    plain = client.post("/api/rules/category", data='{"merchant_id": 1}', content_type="text/plain", headers=ORIGIN)
    assert plain.status_code == 415
    for origin in ({"Origin": "http://evil.example"}, {"Origin": "http://localhost.attacker.example:8765"}, {}):
        r = client.post("/api/rules/category", json={"merchant_id": 1, "category": "Groceries"}, headers=origin)
        assert r.status_code == 403
    r = client.post("/api/rules/category", json={"category": "Groceries", "pattern": "x"}, headers={**ORIGIN, "Host": "evil.example:8765"})
    assert r.status_code == 400 and "Access-Control-Allow-Origin" not in r.headers


def test_rule_write_round_trip(client, db, tmp_path):
    from finboard.core import config
    mid = db.execute("SELECT merchant_id FROM v_ledger WHERE merchant = 'RANDOM VPA' LIMIT 1").fetchone()[0]
    before = config.CONFIG.read_text()
    r = client.post("/api/rules/category", json={"merchant_id": mid, "category": "Groceries"}, headers=ORIGIN)
    assert r.status_code == 200, r.json
    out = r.json
    assert out["rule"] == {"kind": "spend", "category": "Groceries", "pattern": "^RANDOM VPA"} and out["resolved"] is False
    cfg = json.loads(config.CONFIG.read_text())
    assert cfg["category_rules"][0] == out["rule"]
    backups = list((config.CONFIG.parent / "data" / "backups").glob("config-*.json"))
    assert len(backups) == 1 and backups[0].read_text() == before
    assert db.execute("SELECT v FROM state WHERE k='resolve_requested'").fetchone()[0] == out["resolve_requested_at"]
    # a new category under an existing group
    r = client.post("/api/rules/category", json={"pattern": "^CAFE ONE", "category": "Coffee", "group": "Lifestyle"}, headers=ORIGIN)
    assert r.status_code == 200 and r.json["new_category"] is True
    assert "Coffee" in json.loads(config.CONFIG.read_text())["analytics"]["spend_groups"]["Lifestyle"]


@pytest.mark.parametrize("body", [{"pattern": "(a+)+$", "category": "Groceries"}, {"pattern": "(x*)*y", "category": "Groceries"},
                                  {"pattern": "(\\w+\\s?)+$", "category": "Groceries"}, {"pattern": "(a)\\1", "category": "Groceries"},
                                  {"pattern": "a" * 200, "category": "Groceries"}, {"pattern": "[", "category": "Groceries"},
                                  {"pattern": "^SHOP", "category": "Not A Category"}, {"merchant_id": 999999, "category": "Groceries"},
                                  {"category": "Groceries"}, ["not", "an", "object"]])
def test_rule_write_rejects_unsafe_or_invalid_rules(client, body):
    from finboard.core import config
    before = config.CONFIG.read_text()
    r = client.post("/api/rules/category", json=body, headers=ORIGIN)
    assert r.status_code == 400 and config.CONFIG.read_text() == before


def test_without_a_build_serves_a_503_page(client, tmp_path, monkeypatch):
    """RULINGS N1: without frontend/dist the server says how to build the UI."""
    from finboard.api import server
    monkeypatch.setattr(server, "DIST", tmp_path / "no-dist")
    for path in ("/", "/cashflow", "/index.html"):
        r = client.get(path)
        assert r.status_code == 503 and b"npm run build" in r.data
    assert client.get("/api/health").status_code == 200



# ---------------------------------------------------------------- day zero (a fresh install)
@pytest.fixture
def empty_client(tmp_path, monkeypatch):
    """A clean install: the example config and an empty database."""
    import sqlite3
    from pathlib import Path
    from flask.testing import FlaskClient
    from finboard.core import config
    from finboard.api import server
    from finboard.store import schema
    config.CONFIG.write_text((Path(__file__).resolve().parents[2] / "config.example.json").read_text())
    con = sqlite3.connect(tmp_path / "empty.db", check_same_thread=False)
    con.row_factory = sqlite3.Row
    schema.create(con)
    monkeypatch.setattr(server, "connect", lambda: con)
    monkeypatch.delenv("FIN_PORT", raising=False)

    class LoopbackClient(FlaskClient):
        def open(self, *args, **kw):
            kw.setdefault("base_url", "http://127.0.0.1:8765")
            return super().open(*args, **kw)

    monkeypatch.setattr(server.app, "test_client_class", LoopbackClient)
    monkeypatch.setitem(server.app.config, "VALIDATE_RESPONSES", True)
    server._cache.clear()
    yield server.app.test_client(), con
    server._cache.clear()


def test_day_zero_overview_shows_setup_steps_not_noise(empty_client):
    client, _ = empty_client
    o = client.get("/api/overview")
    assert o.status_code == 200, o.data[:300]
    kinds = [a["kind"] for a in o.json["attention"]]
    assert kinds == ["setup_mail", "setup_sms", "setup_cas", "setup_bank_statement"]
    assert all(a["link"]["page"] == "health" and len(a["text"]) > 40 for a in o.json["attention"])
    assert all(r["drift"] is None for r in o.json["allocation"])                     # no drift with nothing invested
    assert all(m["status"] in ("before_data", "partial") for m in o.json["series"])


@pytest.mark.parametrize("url", ENDPOINTS[1:])
def test_every_endpoint_answers_on_an_empty_database(empty_client, url):
    client, _ = empty_client
    if "holding?" in url or url.startswith("/api/txns/1"):
        assert client.get(url).status_code == 404
    else:
        r = client.get(url)
        assert r.status_code == 200, (url, r.data[:300])


def test_day_zero_verify_has_no_failures(empty_client):
    from finboard.analytics import materialize, verify
    _, con = empty_client
    materialize.run(con)
    out = verify.run(con, save=False)
    assert out["failed"] == 0 and out["cutover_ready"] is True


# ---------------------------------------------------------------- closed items, unknown platform, no targets/budgets
def test_zero_balance_and_closed_items_are_hidden_unless_asked(client, db):
    from synthetic import TODAY
    import datetime as dt
    db.execute("INSERT INTO balance(account_id, ts, balance_p, kind) VALUES (6, ?, 0, 'statement')",
               ((TODAY - dt.timedelta(days=3)).isoformat() + "T10:00:00",))
    db.execute("""INSERT INTO account(id, key, institution_id, type, name) VALUES (30, 'platform:old app', 3, 'broker', 'Old App')""")
    db.execute("""INSERT INTO instrument(id, key, name, asset_class, provider) VALUES (9, 'INE000000009', 'GONE CO', 'Stocks', 'yahoo')""")
    d0, d1 = (TODAY - dt.timedelta(days=300)).isoformat(), (TODAY - dt.timedelta(days=200)).isoformat()
    db.executemany("INSERT INTO trade(uid, account_id, instrument_id, date, type, units, price, amount_p, origin) VALUES (?,30,9,?,?,10,?,?,'document')",
                   [("g1", d0, "Buy", 100, 100000), ("g2", d1, "Sell", 120, 120000)])
    db.commit()
    from finboard.api import server
    server._cache.clear()
    acc = client.get("/api/accounts").json
    assert acc["hidden_closed"] >= 1 and all(a["account_key"] != "bank:axis:8888" for a in acc["accounts"])
    assert any(a["account_key"] == "bank:axis:8888" for a in client.get("/api/accounts?include_closed=1").json["accounts"])
    plat = client.get("/api/investments?group_by=platform").json
    assert all(r["key"] != "platform:old app" for r in plat["rows"]) and plat["hidden_closed"] >= 1
    assert any(r["key"] == "platform:old app" for r in client.get("/api/investments?group_by=platform&include_closed=1").json["rows"])
    nw = client.get("/api/networth").json
    assert nw["hidden_closed"] >= 1
    nw_all = client.get("/api/networth?include_closed=1").json
    stocks = next(c for c in nw_all["children"] if c["key"] == "Stocks")
    assert any(p["key"] == "platform:old app" for p in stocks["children"])
    # the closed position still counts in the class XIRR either way
    assert next(c for c in nw["children"] if c["key"] == "Stocks")["xirr"] == pytest.approx(stocks["xirr"])


def test_holdings_without_platform_evidence_are_unknown(client, db):
    from synthetic import TODAY
    import datetime as dt
    db.execute("INSERT INTO instrument(id, key, name, asset_class, provider) VALUES (8, 'INE000000008', 'NOWHERE', 'Stocks', 'yahoo')")
    db.execute("INSERT INTO trade(uid, account_id, instrument_id, date, type, units, price, amount_p, origin) VALUES ('n1', NULL, 8, ?, 'Buy', 3, 10, 3000, 'alert')",
               ((TODAY - dt.timedelta(days=10)).isoformat(),))
    db.commit()
    from finboard.api import server
    server._cache.clear()
    row = next(r for r in client.get("/api/investments?group_by=instrument").json["rows"] if r["key"] == "INE000000008")
    assert row["platform"] == {"key": "unknown", "label": "Unknown"}


def test_no_targets_and_no_budgets_unless_configured(client, db):
    from finboard.core import config
    from finboard.api import server
    config.CONFIG.write_text(json.dumps({"category_rules": []}))
    server._cache.clear()
    al = client.get("/api/investments/allocation").json
    assert al["has_targets"] is False and all(r["drift"] is None and r["rebalance_amount"] is None for r in al["rows"])
    o = client.get("/api/overview").json
    assert not any(a["kind"] == "allocation" for a in o["attention"]) and o["this_month"]["avg_basis"].startswith("your usual")
    tree = client.get("/api/spending?period=last_month").json["tree"]
    walk = [tree]
    while walk:
        n = walk.pop()
        assert n.get("budget") is None
        walk += n.get("children") or []
    assert client.get("/api/meta").json["settings"]["monthly_budget"] == {}
