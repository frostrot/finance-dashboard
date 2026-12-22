"""Analytics on a synthetic schema-v3 database: every metric formula, period edges, XIRR, trees, recurring,
investments, accounts, materialised tables and verify (RULINGS C6, C7, C8, C9, C10, C15, C18, C24)."""
import datetime as dt
import json

import pytest

import synthetic
from synthetic import GAP, TODAY, months_ago

CFG = {"category_rules": [], "self_patterns": ["^JANE DOE"],
       "target_allocation": {"Mutual Funds": 0.5, "Stocks": 0.1, "EPF": 0.1, "Cash": 0.3},
       "monthly_budget": {"Groceries": 2500}, "epf_rate": 0.0, "ppf_rate": 0.0}


@pytest.fixture
def cfg():
    from finboard.core import config
    config.CONFIG.write_text(json.dumps(CFG))


@pytest.fixture
def con(tmp_path, cfg):
    c = synthetic.build(tmp_path / "s.db")
    yield c
    c.close()


@pytest.fixture
def s(cfg):
    from finboard.analytics.taxonomy import settings
    return settings()


def rows(con, start=None, end=None, fam=False):
    from finboard.analytics import frame
    return frame.load(con, None, start, end, fam)


# ---------------------------------------------------------------- periods (C6: edges)
def test_periods():
    from finboard.analytics.periods import resolve
    t = dt.date(2026, 5, 15)
    p = resolve("12m", today=t)
    assert (p.start, p.end, p.months, p.partial) == (dt.date(2025, 6, 1), t, 12, True)
    prev = p.compare("prev")
    assert (prev.start, prev.end) == (dt.date(2024, 6, 1), dt.date(2025, 5, 15))          # like-for-like days
    assert resolve("fy", today=t).start == dt.date(2026, 4, 1)
    assert resolve("fy", today=dt.date(2026, 3, 31)).start == dt.date(2025, 4, 1)         # FY boundary
    assert resolve("last_fy", today=t).to_json()["label"] == "FY25-26"
    lm = resolve("last_month", today=t)
    assert (lm.start, lm.end, lm.partial) == (dt.date(2026, 4, 1), dt.date(2026, 4, 30), False)
    assert lm.compare("yoy").end == dt.date(2025, 4, 30)
    assert resolve("2024-02", today=t).end == dt.date(2024, 2, 29)                       # leap February
    feb = resolve("this_month", today=dt.date(2025, 3, 31)).compare("prev")
    assert (feb.start, feb.end) == (dt.date(2025, 2, 1), dt.date(2025, 2, 28))            # day clamps to month end
    assert resolve("this_month", today=t).compare("yoy").end == dt.date(2025, 5, 15)     # partial window yoy
    assert resolve(None, "2026-01-10", "2026-01-20", today=t).months == 1
    for bad in ("fortnight", "0m", "FY2026"):
        with pytest.raises(ValueError):
            resolve(bad, today=t)
    with pytest.raises(ValueError):
        resolve(None, "2026-02-01", "2026-01-01", today=t)


def test_month_equiv():
    from finboard.analytics.hierarchy import month_equiv
    from finboard.analytics.periods import resolve
    t = dt.date(2026, 5, 15)
    assert month_equiv(resolve("last_month", today=t)) == 1.0
    assert month_equiv(resolve("3m", today=t)) == pytest.approx(2 + 15 / 31)


# ---------------------------------------------------------------- XIRR (C6: known values)
def test_xirr_known_values():
    from finboard.analytics.portfolio import xirr
    d = dt.date
    assert xirr([(d(2024, 1, 1), -1000), (d(2025, 1, 1), 1100)]) == pytest.approx(1.1 ** (365 / 366) - 1, abs=1e-6)   # leap year
    assert xirr([(d(2023, 1, 1), -1000), (d(2024, 1, 1), 1100)]) == pytest.approx(0.1, abs=1e-5)
    # spreadsheet XIRR of these flows: -10000, -10000 (6 months later), +21500 (one year) -> ~9.99%
    r = xirr([(d(2023, 1, 1), -10000), (d(2023, 7, 2), -10000), (d(2024, 1, 1), 21500)])
    assert r == pytest.approx(0.0999, abs=1e-3)
    assert xirr([(d(2023, 1, 1), -1000), (d(2024, 1, 1), 800)]) == pytest.approx(-0.2, abs=1e-5)
    assert xirr([(d(2023, 1, 1), -1000)]) is None                                       # no inflow


# ---------------------------------------------------------------- taxonomy
def test_taxonomy_defaults_and_user_regrouping():
    from finboard.core import config
    from finboard.analytics.taxonomy import Taxonomy, merchant_key, rule_pattern, settings
    t = Taxonomy(settings())
    assert t.group("spend", "Groceries") == "Essentials" and t.group("spend", "My thing") == "Other spending"
    assert t.group("refund", "Refunds") == "Refunds" and t.group("spend", "Groceries", stored="Household") == "Household"
    config.CONFIG.write_text(json.dumps({"analytics": {"spend_groups": {"Kids": ["Education", "Toys"]},
                                                       "essential_groups": ["Essentials", "Kids"], "bogus": 1}}))
    s = settings()
    assert Taxonomy(s).group("spend", "Education") == "Kids" and "Education" not in s["spend_groups"]["Essentials"]
    assert s["essential_groups"] == ["Essentials", "Kids"] and "bogus" not in s
    assert merchant_key("NETFLIX.COM 12345") == merchant_key("Netflix") == "NETFLIX"
    assert merchant_key("NEFT 1234") is None                                            # rail words name no merchant
    assert rule_pattern("SHOP NAME 998877") == "^SHOP NAME"


# ---------------------------------------------------------------- cash flow formulas (C6, C7, C10)
def test_monthly_series_formulas(con, s):
    from finboard.analytics import cashflow
    start = months_ago(13, 1)
    series = cashflow.monthly(con, rows(con, start, TODAY), s, start, TODAY, TODAY)
    by = {x["month"]: x for x in series}
    last = by[months_ago(1, 1).strftime("%Y-%m")]
    assert last["income"] == 100000
    assert last["gross_spend"] == 25000 + 649 + 3000 + 1200 + 2000 and last["refunds"] == 500
    assert last["spend"] == last["gross_spend"] - 500                                   # net spend
    assert last["essential_spend"] == 28000                                             # rent + groceries
    assert last["savings"] == 100000 - last["spend"]
    assert last["savings_rate"] == pytest.approx(last["savings"] / 100000)
    assert last["invested"] == 10000 and last["net_invested"] == 10000
    assert last["unallocated"] == pytest.approx(last["savings"] - last["net_invested"])
    assert last["status"] == "complete" and last["gaps"] == []
    assert by[months_ago(2, 1).strftime("%Y-%m")]["spend"] == 31849                    # own transfer (internal) excluded
    assert by[months_ago(GAP, 1).strftime("%Y-%m")]["status"] == "missing"
    assert by[TODAY.strftime("%Y-%m")]["status"] == "partial"
    burn, n = cashflow.burn(series, 6)
    assert n == 6 and burn == pytest.approx((31849 * 5 + 31349) / 6)                    # partial/missing skipped
    assert sum(x["payroll_invested"] for x in series) == 15000                          # EPF is payroll, not cash
    tot = cashflow.window_totals(series)
    assert tot["savings_rate"] == pytest.approx((tot["income"] - tot["spend"]) / tot["income"])


def test_one_silent_account_marks_the_month(con, s):
    """C7: the card goes quiet for a month while the bank keeps flowing -> that month has gaps, not 'complete'."""
    from finboard.analytics import cashflow
    m = months_ago(3, 1).strftime("%Y-%m")
    con.execute("DELETE FROM txn WHERE account_id = 2 AND substr(ts, 1, 7) = ?", (m,))
    st = cashflow.completeness(con, [m], TODAY)[m]
    assert st["status"] == "gaps" and [g["label"] for g in st["gaps"]] == ["Example CC xx1234"]


def test_family_accounts_excluded_by_default(con, s):
    """C18: a family account's flows stay out of my cash flow unless include_family."""
    from finboard.analytics import cashflow
    con.execute("INSERT INTO account(id, key, type, name, owner, included) VALUES (9,'bank:family:7777','bank','Family xx7777','family',0)")
    con.execute("""INSERT INTO txn(uid, account_id, ts, direction, amount_p, kind, rail, origin)
                   VALUES ('fam1', 9, ?, 'debit', 5000000, 'spend', 'upi', 'alert')""", (months_ago(1, 9).isoformat() + "T10:00:00",))
    start, end = months_ago(1, 1), months_ago(1, 28)
    mine = cashflow.monthly(con, rows(con, start, end), s, start, end, TODAY)[0]
    house = cashflow.monthly(con, rows(con, start, end, fam=True), s, start, end, TODAY, include_family=True)[0]
    assert house["spend"] - mine["spend"] == 50000


def test_split_matrix(con):
    from finboard.analytics import cashflow
    start, end = months_ago(2, 1), months_ago(1, 28)
    m = cashflow.split(rows(con, start, end), "rail", start, end, top=1)
    assert m["keys"] == [{"key": "upi", "label": "UPI"}, {"key": "others", "label": "1 others"}]
    assert m["rows"][0]["values"] == {"upi": 27000, "others": 4849}


# ---------------------------------------------------------------- hierarchy (C10 exact sums, C27 keys)
def _walk(n):
    yield n
    for c in n.get("children") or []:
        yield from _walk(c)


def test_spending_tree(con, s):
    from finboard.analytics import hierarchy
    from finboard.analytics.periods import resolve
    per = resolve("last_month", today=TODAY)
    cur = rows(con, per.start, per.end)
    cp = per.compare("prev")
    gkey = {r["category"]: r["category_key"] for r in cur}
    tree = hierarchy.build(cur, hierarchy.SPEND_LEVELS, hierarchy.spend_value,
                           compare={"prev": (rows(con, cp.start, cp.end), 1.0)},
                           budget={("category", gkey["Groceries"]): 2500}, top=10)
    assert tree["value_p"] == 3134900 and tree["value"] == 31349                     # net spend: refunds negative
    for n in _walk(tree):                                                               # every node = sum of children, exactly
        if n.get("children"):
            assert n["value_p"] == sum(c["value_p"] for c in n["children"])
    groups = {g["label"]: g for g in tree["children"]}
    ess = groups["Essentials"]
    assert ess["key"].startswith("g") and ess["share"] == pytest.approx(28000 / 31349)
    assert ess["budget"] == 2500
    groc = next(c for c in ess["children"] if c["label"] == "Groceries")
    assert groc["budget_used"] == pytest.approx(3000 / 2500)
    assert groc["filters"] == {"group": ess["key"], "category": groc["key"]} and groc["key"].isdigit()
    assert groc["children"][0]["label"] == "SHOP NAME" and groc["children"][0]["key"].isdigit()
    assert groups["Refunds"]["value"] == -500 and tree["compare"]["prev"]["delta"] == -500


def test_tree_folds_others_and_keeps_stopped_keys():
    from finboard.analytics import hierarchy
    mk = lambda m, a: {"kind": "spend", "direction": "debit", "amount_p": a, "merchant_ref": m, "merchant": m.upper()}
    cur = [mk(f"m{i}", 1000 * (i + 1)) for i in range(5)]
    t = hierarchy.build(cur, ("merchant",), hierarchy.spend_value, compare={"prev": ([mk("gone", 9900)], 1.0)}, top=2)
    keys = [c["key"] for c in t["children"]]
    assert keys == ["m4", "m3", "others"]
    o = t["children"][-1]
    assert o["others"] and o["value"] == 60 and o["count"] == 3 and o["excluded_keys"] == ["m4", "m3"]
    assert o["compare"]["prev"]["value"] == 99                                         # 'gone' stopped: still compared


# ---------------------------------------------------------------- recurring
def test_recurring_streams(con, s):
    from finboard.analytics import recurring
    st = recurring.detect(rows(con, months_ago(24, 1), TODAY), s, TODAY)
    by = {x["merchant"]: x for x in st}
    assert by["ACME PAYROLL"]["type"] == "income" and by["ACME PAYROLL"]["period"] == "monthly"
    assert by["JOHN LANDLORD"]["type"] == "rent" and by["JOHN LANDLORD"]["amount"] == 25000
    assert by["NETFLIX.COM"]["type"] == "subscription" and by["NETFLIX.COM"]["status"] == "active"
    assert "CAFE ONE" not in by and "SHOP NAME" not in by and "PAYMENT RECEIVED" not in by
    assert by["NETFLIX.COM"]["key"] == f"debit:m{by['NETFLIX.COM']['merchant_id']}:card:example:1234:monthly"
    summ = recurring.summary(st)
    assert summ["committed_monthly_out"] == pytest.approx(sum(x["monthly_equiv"] for x in st if x["direction"] == "debit"))
    up = recurring.upcoming(st, TODAY, 35)
    assert up and all(TODAY.isoformat() <= u["date"] for u in up)


def _mk(d, amount, merchant="EXAMPLE STREAM", **kw):
    return {"kind": "spend", "direction": "debit", "amount_p": round(amount * 100), "category": "Entertainment",
            "category_key": "7", "group": "Lifestyle", "merchant": merchant, "merchant_ref": "none", "merchant_id": None,
            "ts": d.isoformat() + "T09:00:00", "id": hash((d, amount)) % 10 ** 6, "uid": f"{d}-{amount}",
            "account": "X", "account_key": "card:x:1", "account_id": 1, "rail": "Card", "category_id": 7, **kw}


def test_recurring_status_cadence_and_price_change():
    from finboard.analytics import recurring
    S = {"recurring_exclude_categories": []}
    base = dt.date(2026, 1, 1)
    q = [_mk(base + dt.timedelta(days=91 * i), 1499) for i in range(4)]
    assert recurring.detect(q, S, base + dt.timedelta(days=283))[0]["period"] == "quarterly"
    assert recurring.detect(q, S, base + dt.timedelta(days=283))[0]["status"] == "active"
    assert recurring.detect(q, S, base + dt.timedelta(days=423))[0]["status"] == "late"
    assert recurring.detect(q, S, base + dt.timedelta(days=573))[0]["status"] == "stopped"
    missed = [_mk(base + dt.timedelta(days=d), 499) for d in (0, 30, 61, 122, 152, 183)]        # two months lost
    assert recurring.detect(missed, S, base + dt.timedelta(days=190))[0]["period"] == "monthly"
    nameless = [_mk(base + dt.timedelta(days=30 * i), 90000 + i, merchant="NEFT 1234", kind="income", direction="credit",
                    category="Salary", group="Earned") for i in range(4)]
    st = recurring.detect(nameless, S, base + dt.timedelta(days=95))
    assert st[0]["type"] == "income" and st[0]["key"].startswith("credit:income:Salary:")
    irregular = [_mk(base + dt.timedelta(days=d), 499) for d in (0, 9, 50, 52, 140)]
    assert recurring.detect(irregular, S, base + dt.timedelta(days=150)) == []
    # a price rise keeps the stream (and its key); the change is reported
    before = [_mk(base + dt.timedelta(days=30 * i), 499) for i in range(4)]
    after = before + [_mk(base + dt.timedelta(days=30 * i), 649) for i in range(4, 6)]
    k0 = recurring.detect(before, S, base + dt.timedelta(days=100))[0]["key"]
    st = recurring.detect(after, S, base + dt.timedelta(days=160))
    assert len(st) == 1 and st[0]["key"] == k0 and st[0]["amount_change"] == 0 and st[0]["last_amount"] == 649
    st = recurring.detect(after[:5], S, base + dt.timedelta(days=130))
    assert st[0]["key"] == k0 and st[0]["amount_change"] == 150


# ---------------------------------------------------------------- investments (C8)
def test_levels_reconcile_and_xirr_is_union_of_children(con, s):
    from finboard.analytics import investments, portfolio
    from finboard.analytics.accounts import accounts
    p = portfolio.compute(con)
    for g in ("class", "platform", "instrument"):
        r = investments.returns(con, p, g)
        assert sum(x["value"] for x in r["rows"]) == pytest.approx(p["investments"])
        assert all(x["xirr_basis"] == investments.XIRR_BASIS for x in r["rows"])
    epf = next(h for h in p["holdings"] if h["key"] == "EPF:EPF")
    assert epf["value"] == pytest.approx(60000 + 5000) and epf["invested"] == pytest.approx(55000)
    tree = investments.networth_tree(con, p, accounts(con), s, [])
    assert tree["value"] == pytest.approx(p["net_worth"])
    assert sum(c["value"] for c in tree["children"]) == pytest.approx(p["net_worth"])
    b = investments.Book(con, p)
    for cls in (c for c in tree["children"] if c["level"] == "class" and c["key"] != "Cash"):
        assets = {k for k in b.keys() if b.class_of(k) == cls["key"]}
        assert cls["xirr"] == pytest.approx(b.node(assets, TODAY)["xirr"])
        union = set()
        for plat in cls["children"]:
            for leaf in plat["children"]:
                union |= {k for k in assets if b.platform[k][1] == plat["key"]
                          and (k not in b.held if leaf["key"] == "closed" else k[0] == leaf["key"])}
        assert union == assets                                                          # children partition the flows
    stocks = next(c for c in tree["children"] if c["key"] == "Stocks")
    assert stocks["xirr_reliable"] is True
    mf = next(c for c in tree["children"] if c["key"] == "Mutual Funds")
    assert mf["children"][0]["label"] == "Example App" and mf["children"][0]["children"][0]["key"] == "INF000000001"


def test_instrument_in_two_accounts_is_one_position_per_account(con):
    """The same share held in the user's demat and a family member's: each account keeps its own FIFO lots, cost and
    platform; the instrument row is their sum and is never labelled with just one account."""
    from finboard.analytics import investments, portfolio
    b = synthetic.TODAY - dt.timedelta(days=430)        # bought in the other account before the first account's buy
    con.execute("INSERT INTO account(id, key, institution_id, type, name) VALUES (7,'platform:other broker',3,'broker','Other Broker')")
    con.execute("INSERT INTO trade(uid, account_id, instrument_id, date, type, units, price, amount_p, origin) "
                "VALUES ('x1',7,2,?,'Buy',20,400,?,'document')", (b.isoformat(), synthetic.P(8000)))
    con.commit()
    p = portfolio.compute(con)
    h = next(x for x in p["holdings"] if x["key"] == "INE000000001")
    assert h["units"] == pytest.approx(25) and h["invested"] == pytest.approx(2500 + 8000)
    assert h["platform_key"] is None and "Example Broker" in h["platform"] and "Other Broker" in h["platform"]
    pos = {x["platform_key"]: x for x in h["positions"]}
    # the sale in Example Broker consumed Example Broker's lot, not the older lot in the other account
    assert pos["platform:example broker"]["units"] == pytest.approx(5)
    assert pos["platform:example broker"]["invested"] == pytest.approx(2500)
    assert pos["platform:other broker"]["units"] == pytest.approx(20)
    assert pos["platform:other broker"]["invested"] == pytest.approx(8000)
    by_plat = {r["key"]: r for r in investments.returns(con, p, "platform")["rows"]}
    assert by_plat["platform:example broker"]["value"] == pytest.approx(5 * 800)
    assert by_plat["platform:other broker"]["value"] == pytest.approx(20 * 800)
    inst = next(r for r in investments.returns(con, p, "instrument")["rows"] if r["key"] == "INE000000001")
    assert inst["value"] == pytest.approx(25 * 800) and inst["count"] == 1
    detail = investments.holding(con, p, "INE000000001")
    assert sorted((l["platform"], l["units"]) for l in detail["lots"]) == [("Example Broker", 5), ("Other Broker", 20)]
    assert [(r["buy_date"], r["cost"]) for r in detail["realized"]] == [((synthetic.TODAY - dt.timedelta(days=400)).isoformat(), 2500)]


def test_allocation_drift(con, s):
    from finboard.analytics import investments, portfolio
    a = investments.allocation(portfolio.compute(con), s)
    r = {x["class"]: x for x in a["rows"]}
    assert r["Mutual Funds"]["drift"] == pytest.approx(r["Mutual Funds"]["value"] / a["total"] - 0.5)
    assert r["Mutual Funds"]["rebalance_amount"] == pytest.approx(0.5 * a["total"] - r["Mutual Funds"]["value"])
    assert sum(x["rebalance_amount"] for x in a["rows"] if x["target"] is not None) == pytest.approx(0, abs=1e-6)


def test_holding_lots_and_realised(con):
    from finboard.analytics import investments, portfolio
    p = portfolio.compute(con)
    h = investments.holding(con, p, "INE000000001")
    assert h["label"] == "EXAMPLE" and len(h["lots"]) == 1 and h["lots"][0]["units"] == 5 and h["lots"][0]["term"] == "long"
    assert h["realized"][0]["gain"] == pytest.approx(3500 - 2500) and h["realized"][0]["term"] == "short"
    assert investments.holding(con, p, "NOPE") is None


def test_sip_discipline(con):
    from finboard.analytics import investments
    row = investments.sips(con)["rows"][0]
    assert row["status"] == "active" and row["monthly_amount"] == 10000
    assert row["missed_months_12m"] == [months_ago(GAP, 1).strftime("%Y-%m")]
    assert row["consistency_12m"] == pytest.approx(11 / 12)


def test_contributions_identity(con):
    """value_end - value_start == sum(net contributions) + sum(market gains)."""
    from finboard.analytics import investments, portfolio
    p = portfolio.compute(con)
    out = investments.contributions(con, p, months_ago(11, 1), TODAY)
    r = out["rows"]
    v0 = r[0]["value"] - r[0]["net_contribution"] - r[0]["market_gain"]
    assert r[-1]["value"] - v0 == pytest.approx(out["total"]["net_contribution"] + out["total"]["market_gain"])
    assert r[-1]["value"] == pytest.approx(p["investments"])                            # history today == live engine


# ---------------------------------------------------------------- accounts (C9, C15)
def test_accounts_rollforward_and_card_cycle(con, s):
    from finboard.analytics.accounts import accounts, liabilities
    a = {x["account_key"]: x for x in accounts(con)}
    bank = a["bank:axis:9999"]
    flows = [t for t in rows(con) if t["account_key"] == "bank:axis:9999" and t["ts"] > bank["anchor"]["ts"]]
    assert bank["balance"] == pytest.approx(200000 + sum(t["amount"] if t["direction"] == "credit" else -t["amount"] for t in flows))
    card = liabilities(con, s)["cards"][0]
    # paid comes from the card's own payment credits after the statement (C15), not from the bank-side link
    paid = con.execute("""SELECT COALESCE(SUM(amount_p), 0) FROM txn WHERE account_id = 2 AND kind = 'card_payment'
                          AND direction = 'credit' AND date > ?""", (card["statement_date"],)).fetchone()[0] / 100
    assert card["paid"] == paid and card["billed"] == max(0, 6000 - paid)
    assert card["due_date_estimated"] is False and card["min_due"] == 500
    assert card["utilisation"] == pytest.approx(card["outstanding"] / 100000)


def test_stale_balances_stay_in_totals_until_closed(con, s):
    """C9: an old balance keeps counting, flagged stale; only a closed account leaves the totals."""
    from finboard.analytics.accounts import accounts
    later = TODAY + dt.timedelta(days=90)
    bank = next(x for x in accounts(con, later) if x["account_key"] == "bank:axis:9999")
    assert bank["stale"] and bank["balance"] > 0
    con.execute("UPDATE account SET closed = ? WHERE key = 'bank:axis:9999'", (TODAY.isoformat(),))
    assert all(x["account_key"] != "bank:axis:9999" for x in accounts(con, later))


# ---------------------------------------------------------------- summary
def test_headline_metrics_and_review_queue(con, s):
    from finboard.analytics import cashflow, portfolio, recurring, summary
    from finboard.analytics.accounts import accounts
    start = months_ago(13, 1)
    r = rows(con, start, TODAY)
    series = cashflow.monthly(con, r, s, start, TODAY, TODAY)
    p = portfolio.compute(con)
    m = {x["id"]: x for x in summary.headline(series, p, accounts(con), s, recurring.summary(recurring.detect(r, s, TODAY)), r, TODAY)}
    complete = [x for x in series if x["status"] == "complete"][-12:]
    inc = sum(x["income"] for x in complete)
    assert m["savings_rate_12m"]["value"] == pytest.approx((inc - sum(x["spend"] for x in complete)) / inc)
    assert m["runway_months"]["value"] == pytest.approx(m["liquid_assets"]["value"] / m["burn"]["value"])
    assert m["emergency_cover"]["value"] == pytest.approx(m["liquid_assets"]["value"] / m["essential_burn"]["value"])
    assert m["emergency_cover"]["status"] == "good" and m["net_worth"]["value"] == p["net_worth"]
    assert all(x["formula"] for x in m.values())
    q = summary.uncategorised(r)
    assert q["rows"][0]["merchant"]["label"] == "RANDOM VPA" and q["rows"][0]["suggested_rule"]["pattern"] == "^RANDOM VPA"
    assert q["categorised_share"] == pytest.approx(1 - q["unclassified"] / q["spend"])


# ---------------------------------------------------------------- materialised tables and verify (C24, C6)
def test_materialize_is_idempotent_and_matches_live(con):
    from finboard.analytics import materialize, portfolio, store
    n1 = materialize.run(con)
    a = (con.execute("SELECT * FROM networth_daily ORDER BY date").fetchall(),
         con.execute("SELECT * FROM recurring_stream ORDER BY stream_key").fetchall())
    materialize.run(con)
    b = (con.execute("SELECT * FROM networth_daily ORDER BY date").fetchall(),
         con.execute("SELECT * FROM recurring_stream ORDER BY stream_key").fetchall())
    assert [tuple(x) for x in a[0]] == [tuple(x) for x in b[0]] and [tuple(x) for x in a[1]] == [tuple(x) for x in b[1]]
    assert n1["recurring_stream"] >= 3
    last = store.networth_daily(con, TODAY.isoformat())[-1]
    p = portfolio.compute(con)
    assert last["invested_value_p"] == round(p["investments"] * 100)
    net = sum((t["amount_p"] if t["type"] != "Sell" else -t["amount_p"]) for t in store.trades(con) if t["type"] in ("Buy", "SIP", "Sell"))
    assert last["contributions_p"] == net


def test_verify_checks(con):
    from finboard.analytics import materialize, verify
    materialize.run(con)
    out = verify.run(con)
    c = {x["name"]: x for x in out["checks"]}
    assert c["networth_today"]["failed"] == 0 and c["networth_today"]["passed"] == 1
    assert {"alert_rollforward", "cas_pre_correction", "networth_jumps", "card_cycle_identity", "mf_units_vs_cas",
            "demat_vs_depository", "bank_statement_rollforward"} <= set(c)
    assert c["alert_rollforward"]["kind"] == "independent" and c["mf_units_vs_cas"]["kind"] == "consistency"
    assert json.loads(con.execute("SELECT v FROM state WHERE k='verify'").fetchone()[0])["checks"]
    # a bank statement that disagrees with the ledger fails the roll-forward check
    con.execute("INSERT INTO balance(account_id, ts, balance_p, kind) VALUES (1, ?, 1, 'statement')",
                ((TODAY - dt.timedelta(days=5)).isoformat() + "T23:59:59",))
    assert {x["name"]: x for x in verify.run(con, save=False)["checks"]}["bank_statement_rollforward"]["failed"] == 1


def test_statement_rollforward_skips_a_gap_between_statements(con):
    """Balance-only statements for October and December with no November statement: the ledger between them rests on
    alerts alone, so the pair is not checkable (skipped with a reason), not a failure."""
    from finboard.analytics import verify
    from finboard.store import documents
    for key, ts, bal in (("oct", "2026-10-31T23:59:59", 100.0), ("dec", "2026-12-31T23:59:59", 999.0)):
        documents.save(con, "bank_balance", key, {"account": "Example Bank xx9999", "ts": ts, "balance": bal}, ts[:10], ts[:10],
                       account="Example Bank xx9999")
    rows = [r for r in verify.statement_rollforward(con) if r["account"].endswith("9999")]
    assert [(r["ok"], r["reason"]) for r in rows] == [(None, "no statement for 2026-11-01 to 2026-11-30")]
    documents.save(con, "bank_balance", "nov", {"account": "Example Bank xx9999", "ts": "2026-11-30T23:59:59", "balance": 100.0},
                   "2026-11-30", "2026-11-30", account="Example Bank xx9999")
    rows = [r for r in verify.statement_rollforward(con) if r["account"].endswith("9999")]
    assert [r["ok"] for r in rows] == [True, False]          # consecutive months are checked again


def test_completeness_flags_tail_silence_and_ignores_sporadic_accounts(con):
    """C7: a regular source that stops reporting is flagged up to the current month; a rarely used account never is."""
    from finboard.analytics import cashflow
    last2 = [months_ago(2, 1).strftime("%Y-%m"), months_ago(1, 1).strftime("%Y-%m")]
    con.execute("DELETE FROM txn WHERE account_id = 2 AND substr(ts, 1, 7) >= ?", (last2[0],))       # card goes silent
    con.execute("INSERT INTO account(id, key, type, name) VALUES (12, 'wallet:rare:1', 'wallet', 'Rare Wallet')")
    for n in (12, 5):                                                                                 # 2 rows in 8 months
        con.execute("""INSERT INTO txn(uid, account_id, ts, direction, amount_p, kind, rail, origin)
                       VALUES (?, 12, ?, 'debit', 10000, 'spend', 'upi', 'alert')""", (f"rare{n}", months_ago(n, 4).isoformat() + "T10:00:00"))
    st = cashflow.completeness(con, last2 + [months_ago(8, 1).strftime("%Y-%m")], TODAY)
    for m in last2:
        assert st[m]["status"] == "gaps" and [g["key"] for g in st[m]["gaps"]] == ["card:example:1234"]
    assert all(g["key"] != "wallet:rare:1" for v in st.values() for g in v["gaps"])


# ---------------------------------------------------------------- round 2: N2, N3, user decisions, FIRE
def test_epf_is_the_sum_of_members_so_a_closed_member_cannot_zero_it(con):
    """N2: a newer zero-balance passbook of a transferred member closes that member, not EPF."""
    from finboard.analytics import portfolio
    con.execute("""INSERT INTO valuation(instrument_id, account_id, as_of, value_p, kind, detail)
                   VALUES (3, 5, ?, 0, 'passbook', '{"member": "XX0002"}')""", ((TODAY - dt.timedelta(days=20)).isoformat(),))
    epf = next(h for h in portfolio.compute(con)["holdings"] if h["key"] == "EPF:EPF")
    assert epf["value"] == pytest.approx(60000 + 5000)                 # active member + the contribution after it
    hist = portfolio.history(con, dates=[TODAY - dt.timedelta(days=d) for d in (25, 15)])
    assert abs(hist[1]["classes"]["EPF"] - hist[0]["classes"]["EPF"]) < 1      # no cliff on the closed member's date


def test_epf_transfer_between_member_ids_is_never_lost_or_double_counted():
    """Money moved A -> B -> C (job changes): counted once, in transit at the claimed amount until the next member
    shows it; a member's mis-dated zero balance before its move does not empty it."""
    import json
    from finboard.analytics.portfolio import combine_valuations as cv
    v = lambda m, d, val, kind=None: {"account_id": 1, "as_of": d, "value": val, "contributed": None,
                                      "detail": json.dumps({"member": m, **({"kind": kind} if kind else {})})}
    vals = [v("A", "2024-03-31", 400000, "opening"),
            v("B", "2025-03-31", 0, "opening"), v("B", "2025-04-19", 100000), v("B", "2025-07-01", 0, "closing"),
            v("C", "2025-12-10", 820000)]
    moves = [{"member": "A", "date": "2025-05-16", "amount": 420000, "contributions": []},
             {"member": "B", "date": "2025-11-04", "amount": 626000,
              "contributions": [("2025-05-01", 28000), ("2025-06-01", 28000)]}]
    at = lambda d: cv([x for x in vals if x["as_of"] <= d], moves, d)
    assert at("2025-04-30")["value"] == 500000                  # before any move: both members
    jun = at("2025-06-30")
    assert jun["value"] == 100000 + 420000 and jun["as_of"] == "2025-04-19"     # A in transit; B's July zero is ignored
    nov = at("2025-11-30")
    # B moved on (with A's money inside): only B's claim is in transit, less B's own contributions after as_of,
    # which the caller adds at cost with every other contribution after as_of
    assert nov["value"] == 626000 - 56000 and nov["as_of"] == "2025-04-19"
    assert at("2025-12-31")["value"] == 820000                  # C shows it: nothing in transit, nothing twice


def test_verify_flags_unexplained_networth_jumps(con):
    from finboard.analytics import materialize, verify
    materialize.run(con)
    j = verify.networth_jumps(con)
    assert not [x for x in j if x["ok"] is False]
    assert [x["explained_by"] for x in j if x["ok"] is None] == ["valuation"]      # the EPF passbook arriving
    d = (TODAY - dt.timedelta(days=3)).isoformat()
    con.execute("UPDATE networth_daily SET invested_value_p = invested_value_p * 2 WHERE date = ?", (d,))
    bad = [x for x in verify.networth_jumps(con) if x["ok"] is False]
    assert bad and bad[0]["date"] == d


def test_alert_rollforward_uses_alert_balances(con):
    """N3: alert-reported balances are an independent test of the alert-built ledger."""
    from finboard.analytics import verify
    rows = con.execute("SELECT ts, direction, amount_p FROM txn WHERE account_id = 1 ORDER BY ts, id").fetchall()
    bal = 10_000_000
    for i, (ts, d, a) in enumerate(rows):
        bal += a if d == "credit" else -a
        if i % 3 == 0:
            con.execute("INSERT OR IGNORE INTO balance(account_id, ts, balance_p, kind) VALUES (1, ?, ?, 'alert')", (ts, bal))
    r = next(x for x in verify.alert_rollforward(con) if x["account"] == "bank:axis:9999")
    assert r["ok"] is True and r["share_within_1"] == 1.0 and r["pairs"] >= 10
    con.execute("UPDATE balance SET balance_p = balance_p + 50000 WHERE kind = 'alert' AND rowid % 2 = 0")
    r = next(x for x in verify.alert_rollforward(con) if x["account"] == "bank:axis:9999")
    assert r["ok"] is False and r["over_1"] > 0


def test_cas_check_measures_the_ledger_before_authority_correction(con):
    from finboard.analytics import verify
    con.execute("INSERT INTO document(id, doc_key, kind, payload, added) VALUES (1, 'cas1', 'cas_demat', '{}', ?)", (TODAY.isoformat(),))
    sip_units = con.execute("SELECT SUM(units) FROM trade WHERE instrument_id = 1").fetchone()[0]
    con.executemany("INSERT INTO holding_snapshot(document_id, instrument_id, as_of, units, scope) VALUES (1, ?, ?, ?, 'depository')",
                    [(1, TODAY.isoformat(), sip_units), (2, TODAY.isoformat(), 5)])
    con.execute("UPDATE trade SET origin='cas_adjust' WHERE instrument_id = 2")
    rows, stats, gate = verify.cas_pre_correction(con, 100000)
    ok = {r["instrument"]: r["ok"] for r in rows}
    assert ok["INF000000001"] is True                   # alert-built SIP units agree with the statement
    assert ok["INE000000001"] is False                  # the stock exists only through the statement's own adjustment
    assert stats["agreeing_share"] == 0.5 and gate is False
    con.execute("UPDATE trade SET origin='document' WHERE instrument_id = 2")
    ok = {r["instrument"]: r["ok"] for r in verify.cas_pre_correction(con, 100000)[0]}
    assert ok["INE000000001"] is True                   # a tradebook / exchange document is independent of the CAS


def test_cas_check_allows_purchases_still_settling(con):
    """A purchase made in the last days before the statement date reaches the demat/folio after it (settlement lag)."""
    import datetime as dt
    from finboard.analytics import verify
    con.execute("INSERT INTO document(id, doc_key, kind, payload, added) VALUES (1, 'cas1', 'cas_demat', '{}', ?)", (TODAY.isoformat(),))
    total = con.execute("SELECT SUM(units) FROM trade WHERE instrument_id = 1").fetchone()[0]
    last_day, last_units = con.execute("SELECT date, units FROM trade WHERE instrument_id = 1 ORDER BY date DESC LIMIT 1").fetchone()
    def check(days_after):
        as_of = (dt.date.fromisoformat(last_day[:10]) + dt.timedelta(days=days_after)).isoformat()
        con.execute("DELETE FROM holding_snapshot")
        con.execute("INSERT INTO holding_snapshot(document_id, instrument_id, as_of, units, scope) VALUES (1, 1, ?, ?, 'depository')",
                    (as_of, total - last_units))
        return next(r for r in verify.cas_pre_correction(con, 100000)[0] if r["instrument"] == "INF000000001")
    r = check(1)
    assert r["ok"] is True and r["note"] == "matches once in-flight allotments settle"
    assert check(10)["ok"] is False                     # ten days on, a missing allotment is a real gap


def test_people_credits_net_against_spend_and_family_inbound_is_neither(con, s):
    from finboard.core import config
    from finboard.analytics import cashflow, frame, hierarchy
    from finboard.analytics.taxonomy import Taxonomy, settings
    day = months_ago(1, 18).isoformat() + "T10:00:00"
    cat = {r[1]: r[0] for r in con.execute("SELECT id, name FROM category WHERE parent_id IS NOT NULL")}
    con.execute("""INSERT INTO txn(uid, account_id, ts, direction, amount_p, category_id, kind, rail, origin)
                   VALUES ('back1', 1, ?, 'credit', 120000, ?, 'income', 'upi', 'alert')""", (day, cat["Received from people"]))
    con.execute("INSERT INTO account(id, key, type, name, owner, included) VALUES (20, 'bank:fam:1', 'bank', 'Family xx0001', 'family', 0)")
    fam_out = con.execute("""INSERT INTO txn(uid, account_id, ts, direction, amount_p, kind, rail, origin)
                             VALUES ('fam_out', 20, ?, 'debit', 300000, 'transfer', 'imps', 'alert')""", (day,)).lastrowid
    fam_in = con.execute("""INSERT INTO txn(uid, account_id, ts, direction, amount_p, kind, rail, origin)
                            VALUES ('fam_in', 1, ?, 'credit', 300000, 'income', 'imps', 'alert')""", (day,)).lastrowid
    con.execute("INSERT INTO link(kind, txn_id, other_txn_id, amount_p) VALUES ('family_transfer', ?, ?, 300000)", (fam_out, fam_in))
    start, end = months_ago(1, 1), months_ago(1, 28)
    base = cashflow.monthly(con, frame.load(con, None, start, end), s, start, end, TODAY)[0]
    config.CONFIG.write_text(json.dumps({**CFG, "analytics": {"people_credits": "net_against_spend"}}))
    s2 = settings()
    rows = frame.load(con, Taxonomy(s2), start, end)
    m = cashflow.monthly(con, rows, s2, start, end, TODAY)[0]
    assert base["income"] == 100000 + 1200 and m["income"] == 100000          # not income when netted
    assert m["received_back"] == 1200 and m["spend"] == base["spend"] - 1200
    assert m["family_in"] == 3000 and base["family_in"] == 3000               # neither income nor netted
    tree = hierarchy.build(rows, hierarchy.SPEND_LEVELS, hierarchy.spend_value)
    assert {g["label"]: g["value"] for g in tree["children"]}["Received back"] == -1200


def test_fire_known_values():
    from finboard.analytics import goals
    T = 12 * 500000 / 0.035
    assert round(T / 1e7, 2) == 17.14                                          # Rs 17.14 Cr
    P, C, r = 2e7, 2.4e6, 0.05
    n = goals.years_to_target(P, C, T, r)
    assert goals.corpus_after(P, C, r, n) == pytest.approx(T, rel=1e-9)        # the corpus reaches T after n years
    assert goals.years_to_target(T, 0, T, r) == 0 and goals.years_to_target(-1e6, -1, T, r) is None
    assert goals.years_to_target(1e6, 0, 2e6, 0.0) is None and goals.years_to_target(1e6, 1e5, 2e6, 0.0) == 10
    req = goals.required_annual(P, T, r, 20)
    assert goals.corpus_after(P, req, r, 20) == pytest.approx(T, rel=1e-9)


def test_fire_goal_from_the_ledger(con, s):
    from finboard.analytics import cashflow, goals, portfolio
    from finboard.analytics.accounts import accounts
    start = months_ago(13, 1)
    series = cashflow.monthly(con, rows(con, start, TODAY), s, start, TODAY, TODAY)
    p = portfolio.compute(con)
    g = goals.fire(p, accounts(con), series, {"monthly_passive_income": 500000, "exclude_classes": ["Stocks"],
                                              "target_year": TODAY.year + 20})
    assert g["target_corpus_today"] == pytest.approx(12 * 500000 / 0.035)
    assert g["breakdown"]["excluded"][0]["key"] == "Stocks"
    assert any(i["key"] == "EPF" and i["locked"] for i in g["breakdown"]["included"])
    assert g["investable_now"] == pytest.approx(sum(i["value"] for i in g["breakdown"]["included"]))
    assert g["progress"] == pytest.approx(g["investable_now"] / g["target_corpus_today"])
    assert g["trailing_12m_net_investing"] > 0 and g["window"]["months"] == 12
    assert len(g["projection"]) == (int(-(-g["years_to_fi"] // 1)) + 6 if g["years_to_fi"] is not None else 41)
    assert g["required_monthly_investment"] > 0
    src = {a["key"]: a["source"] for a in g["assumptions"]}
    assert src["swr"] == "default" and src["exclude_classes"] == "config" and src["target_year"] == "config"
    assert goals.fire(p, [], series, {}) is None


def test_materialize_since_equals_full_recompute(con):
    """N7: recomputing networth_daily from a date gives exactly the full recompute."""
    from finboard.analytics import materialize
    materialize.run(con)
    full = [tuple(r) for r in con.execute("SELECT * FROM networth_daily ORDER BY date")]
    since = (TODAY - dt.timedelta(days=45)).isoformat()
    con.execute("UPDATE networth_daily SET invested_value_p = 1 WHERE date >= ?", (since,))      # stale rows to replace
    materialize.run(con, since=since)
    assert [tuple(r) for r in con.execute("SELECT * FROM networth_daily ORDER BY date")] == full


def test_alert_ordering_artefacts_are_listed_not_failed(con):
    from finboard.analytics import verify
    rows = con.execute("SELECT ts, direction, amount_p FROM txn WHERE account_id = 1 ORDER BY ts, id").fetchall()
    bal = 10_000_000
    for i, (ts, d, a) in enumerate(rows):
        bal += a if d == "credit" else -a
        con.execute("INSERT OR IGNORE INTO balance(account_id, ts, balance_p, kind) VALUES (1, ?, ?, 'alert')", (ts, bal))
    # a same-day debit the bank booked before the alert that reported the balance (alert order != event order)
    ts4 = rows[4][0]
    con.execute("""INSERT INTO txn(uid, account_id, ts, direction, amount_p, kind, rail, origin)
                   VALUES ('late1', 1, ?, 'debit', 77700, 'spend', 'upi', 'alert')""", (ts4[:10] + "T23:00:00",))
    con.execute("UPDATE balance SET balance_p = balance_p - 77700 WHERE account_id = 1 AND kind = 'alert' AND ts >= ?", (ts4,))
    r = next(x for x in verify.alert_rollforward(con) if x["account"] == "bank:axis:9999")
    assert r["ok"] is True and r["over_1"] == 0


def test_savings_rate_blank_without_real_income(con, s):
    """A month whose income is a sliver of the usual (a stray interest credit, a gap) has no savings rate, instead of an
    absurd -600000% that wrecks the chart's axis."""
    from finboard.analytics import cashflow
    start = months_ago(13, 1)
    series = cashflow.monthly(con, rows(con, start, TODAY), s, start, TODAY, TODAY)
    paid = sorted(x["income"] for x in series if x["income"] > 0)
    floor = paid[len(paid) // 2] * cashflow.MIN_INCOME_SHARE
    for x in series:
        if 0 < x["income"] < floor:
            assert x["savings_rate"] is None
        if x["savings_rate"] is not None:
            assert x["savings_rate"] > -10                       # never the -6000x blow-up
    fake = [dict(x) for x in series]
    assert any(x["savings_rate"] is not None for x in series)



def test_months_before_the_ledger_are_before_data_not_missing(con):
    from finboard.analytics import cashflow
    early = months_ago(20, 1).strftime("%Y-%m")
    st = cashflow.completeness(con, [early, months_ago(GAP, 1).strftime("%Y-%m")], TODAY)
    assert st[early]["status"] == "before_data" and st[months_ago(GAP, 1).strftime("%Y-%m")]["status"] == "missing"


def test_no_allocation_drift_before_anything_is_invested():
    from finboard.analytics import investments
    p = {"investments": 0, "allocation": [{"class": "Mutual Funds", "value": 0, "pct": 0, "target": 0.6},
                                          {"class": "Cash", "value": 1000, "pct": 1.0, "target": 0.4}]}
    a = investments.allocation(p, {"rebalance_band": 0.05})
    assert all(r["drift"] is None and not r["off_target"] for r in a["rows"])


def test_sip_instalments_recorded_as_buys(monkeypatch):
    """Statements and order mails record instalments as plain buys; recurring same-amount buys are the SIP, a one-off
    lump sum is not, and the SIP stays active."""
    from finboard.analytics import investments, portfolio
    t = lambda d, typ, amt: {"asset": "FUND", "name": "Example Fund", "asset_class": "Mutual Funds", "date": d,
                             "type": typ, "amount_p": amt, "platform": "Example Broker", "platform_key": "platform:example broker"}
    trades = [t(months_ago(i, 5).isoformat(), "SIP", 1_000_000) for i in (6, 5, 4)] + \
             [t(months_ago(i, 5).isoformat(), "Buy", 1_000_000 - 37) for i in (3, 2, 1)] + \
             [t(months_ago(1, 9).isoformat(), "Buy", 5_000_000)]
    monkeypatch.setattr(portfolio, "load_trades", lambda con: trades)
    # judged 20 days after the last instalment (always inside the active window, whatever day the suite runs)
    row = investments.sips(None, today=months_ago(1, 5) + dt.timedelta(days=20))["rows"][0]
    assert row["status"] == "active" and row["last"] == months_ago(1, 5).isoformat() and row["count"] == 6


def test_nil_cost_monthly_credits_are_not_a_sip(monkeypatch):
    """Interest or rewards credited every month at nil cost (crypto Earn, for one) recur, but are no instalment."""
    from finboard.analytics import investments, portfolio
    t = lambda d: {"asset": "COIN", "name": "COIN", "asset_class": "Crypto", "date": d, "type": "Buy", "amount_p": 0,
                   "platform": "Example Exchange", "platform_key": "platform:example exchange"}
    monkeypatch.setattr(portfolio, "load_trades", lambda con: [t(months_ago(i, 28).isoformat()) for i in range(15, 0, -1)])
    assert investments.sips(None, today=TODAY)["rows"] == []


def test_moves_split_market_new_trades_and_back_dated_imports(con):
    """Since yesterday's snapshot: a price move, a trade dated today, and a statement imported today that adds an old
    purchase (the kind of import that once doubled a holding) land in separate buckets that add up to the change. An
    old correction that is only re-keyed (its holding already counted) is no data change."""
    from finboard.analytics import moves, portfolio, store
    assert moves.compute(con, portfolio.compute(con, today=TODAY), TODAY)["available"] is False
    yday = (TODAY - dt.timedelta(days=1)).isoformat()
    p0 = portfolio.compute(con, today=TODAY - dt.timedelta(days=1))
    slim = {k: p0[k] for k in ("net_worth", "investments", "invested", "cash", "card_due", "xirr")}
    slim["classes"] = {x["class"]: x["value"] for x in p0["classes"]}
    slim["holdings"] = {h["key"]: [h["units"], h["price"]] for h in p0["holdings"] if h["price"] is not None and h["class"] != "EPF"}
    store.write_snapshot(con, yday, slim)

    con.executemany("INSERT OR REPLACE INTO price(instrument_id, date, price) VALUES (?,?,?)",
                    [(1, TODAY.isoformat(), 121), (2, TODAY.isoformat(), 820)])
    con.execute("INSERT INTO trade(uid, account_id, instrument_id, date, type, units, price, amount_p, origin) "
                "VALUES ('today-sip', 3, 1, ?, 'SIP', ?, 121, 1000000, 'alert')", (TODAY.isoformat(), 10000 / 121))
    old = (TODAY - dt.timedelta(days=200)).isoformat()
    doc = con.execute("INSERT INTO document(doc_key, kind, file_name, added, payload) VALUES ('stmt-x', 'tradebook', 'x.pdf', ?, '{}')",
                      (TODAY.isoformat() + "T10:00:00",)).lastrowid
    src = con.execute("INSERT INTO source(key, kind, document_id) VALUES ('doc:stmt-x#1', 'document', ?)", (doc,)).lastrowid
    tid = con.execute("INSERT INTO trade(uid, account_id, instrument_id, date, type, units, price, amount_p, origin) "
                      "VALUES ('old-buy', 4, 2, ?, 'Buy', 5, 600, 300000, 'document')", (old,)).lastrowid
    con.execute("INSERT INTO trade_source(trade_id, source_id, role) VALUES (?, ?, 'created')", (tid, src))
    con.execute("UPDATE trade SET uid = 'rekeyed' WHERE uid = 't0'")       # same trade, new identity and source today
    con.execute("INSERT INTO trade_source(trade_id, source_id, role) SELECT id, ?, 'created' FROM trade WHERE uid='rekeyed'", (src,))

    p = portfolio.compute(con, today=TODAY)
    m = moves.compute(con, p, TODAY)
    assert m["available"] and m["base_date"] == yday
    assert m["change"] == pytest.approx(p["net_worth"] - p0["net_worth"])
    assert sum(m["buckets"].values()) == pytest.approx(m["change"])
    row = {r["instrument"]["label"]: r for r in m["rows"]}
    stock, fund = row["EXAMPLE"], row["Example Index Fund"]
    assert stock["market"] == pytest.approx(5 * 20) and stock["back_dated"] == pytest.approx(5 * 820)
    assert stock["new_trades"] == 0 and stock["units_then"] == pytest.approx(5)
    assert fund["new_trades"] == pytest.approx(10000) and fund["back_dated"] == 0
    assert fund["market"] == pytest.approx(fund["units_then"] * 1)
    assert m["buckets"]["back_dated"] == pytest.approx(4100) and m["transfer"]["amount"] == pytest.approx(10000)
    assert m["transfer"]["count"] == 1 and m["transfer"]["rows"][0]["instrument"]["label"] == "Example Index Fund"
    assert [g["instrument"]["label"] for g in m["gainers"]][:1] == ["Example Index Fund"]
    assert m["note"] is None

    con.execute("DELETE FROM trade WHERE uid = 't1'")          # a trade that was in the baseline is removed
    m = moves.compute(con, portfolio.compute(con, today=TODAY), TODAY)
    fund = {r["instrument"]["label"]: r for r in m["rows"]}["Example Index Fund"]
    assert fund["back_dated"] < 0 and fund["market"] == pytest.approx(fund["units_then"] * 1)
    assert sum(m["buckets"].values()) == pytest.approx(m["change"])


def test_moves_net_money_moved_into_investments_to_zero(monkeypatch):
    """₹50k leaves the bank for three fund purchases: two priced (₹32.5k) and one still at cost awaiting units
    (₹17.5k). With markets +₹16.5k and EPF accrual +₹0.4k, the change reads as markets + interest; the ₹50k is a
    transfer (no effect), not "cash −50k, new trades +32.5k, other +17.5k"."""
    from finboard.analytics import moves
    base = "2030-01-09"
    today = dt.date(2030, 1, 10)
    snap = {"net_worth": 1_000_000.0, "cash": 100_000.0, "card_due": 0.0,
            "classes": {"Mutual Funds": 500_000.0, "Stocks": 200_000.0, "EPF": 200_000.0},
            "holdings": {"FUND-A": [5000.0, 100.0], "STOCK-B": [1000.0, 200.0]}}
    trades = [{"instrument_key": "FUND-A", "instrument": "Fund A", "asset_class": "Mutual Funds", "date": "2030-01-10",
               "signed_units": 200.0, "amount_p": 2_000_000},
              {"instrument_key": "FUND-C", "instrument": "Fund C", "asset_class": "Mutual Funds", "date": "2030-01-10",
               "signed_units": 125.0, "amount_p": 1_250_000},
              {"instrument_key": "PENDING", "instrument": "Fund flows awaiting statement", "asset_class": "Mutual Funds",
               "date": "2030-01-10", "signed_units": 17_500.0, "amount_p": 1_750_000}]

    class Prices:                                                  # not consulted: every holding is in the portfolio
        def __init__(self, con): pass
        def latest(self, k): return (None, None)
        def on(self, k, d): return None
    monkeypatch.setattr(moves.store, "snapshots", lambda con: {base: snap})
    monkeypatch.setattr(moves.store, "trade_units", lambda con: trades)
    monkeypatch.setattr(moves, "PriceBook", Prices)
    h = lambda key, asset, cls, units, price, value: {"key": key, "asset": asset, "class": cls, "platform": "Example Broker",
                                                     "units": units, "price": price, "value": value}
    # markets: FUND-A 5000 x +1.3 = +6.5k, STOCK-B 1000 x +10 = +10k; new units valued at today's price
    hold = [h("FUND-A", "Fund A", "Mutual Funds", 5200.0, 101.3, 5200 * 101.3),
            h("FUND-C", "Fund C", "Mutual Funds", 125.0, 100.0, 12_500.0),
            h("PENDING", "Fund flows awaiting statement", "Mutual Funds", 17_500.0, None, 17_500.0),
            h("STOCK-B", "Stock B", "Stocks", 1000.0, 210.0, 210_000.0),
            h("EPF", "EPF", "EPF", 1, None, 200_400.0)]
    mf = 500_000.0 + 5000 * 1.3 + 200 * 101.3 + 12_500 + 17_500
    p = {"net_worth": 0.0, "cash": 50_000.0, "card_due": 0.0, "holdings": hold,
         "classes": [{"class": "Mutual Funds", "value": mf}, {"class": "Stocks", "value": 210_000.0},
                     {"class": "EPF", "value": 200_400.0}]}
    p["net_worth"] = mf + 210_000.0 + 200_400.0 + 50_000.0
    m = moves.compute(None, p, today)
    b, t = m["buckets"], m["transfer"]
    priced_in = 200 * 101.3 + 12_500
    assert m["change"] == pytest.approx(16_500 + 400 + (priced_in - 32_500))
    assert sum(b.values()) == pytest.approx(m["change"])
    assert b["market"] == pytest.approx(16_500) and b["interest"] == pytest.approx(400)
    assert b["spending_income"] == pytest.approx(priced_in - 32_500)           # the fills' rounding, nothing else
    assert b["back_dated"] == 0 and abs(b["unexplained"]) < 1e-6
    assert t["amount"] == pytest.approx(priced_in + 17_500) and t["cash_change"] == pytest.approx(-50_000)
    assert t["count"] == 3 and t["at_cost"] == pytest.approx(17_500) and t["classes"] == ["Mutual Funds"]
    mfc = {c["class"]: c for c in m["classes"]}["Mutual Funds"]
    assert abs(mfc["unexplained"]) < 1e-6 and mfc["new_trades"] == pytest.approx(priced_in + 17_500)


def test_yearly_splits_each_year_into_money_added_and_growth(con):
    """Calendar and financial years from networth_daily: the first period starts at 0, growth = end - start - added,
    growth % on start + half the money added, and the running period is partial."""
    from finboard.analytics import store, yearly
    con.execute("DELETE FROM networth_daily")
    row = lambda d, v, c: {"date": d, "invested_value_p": v * 100, "cost_p": c * 100, "contributions_p": c * 100,
                           "cash_p": None, "card_outstanding_p": None, "total_p": None, "by_class": {"Stocks": v * 100}}
    store.write_networth_daily(con, [row("2028-06-01", 1000, 1000), row("2028-12-31", 1500, 1200),
                                     row("2029-03-31", 1800, 1400), row("2029-12-31", 2600, 2000),
                                     row("2030-02-10", 2500, 2100)])
    cal = yearly.compute(con, "calendar")["rows"]
    assert [r["label"] for r in cal] == ["2028", "2029", "2030"]
    y28, y29, y30 = cal
    assert y28["start_value"] == 0 and y28["money_added"] == 1200 and y28["growth"] == 300 and y28["start"] == "2028-06-01"
    assert y29["start_value"] == 1500 and y29["money_added"] == 800 and y29["growth"] == 300
    assert y29["growth_pct"] == pytest.approx(300 / (1500 + 400)) and not y29["partial"]
    assert y30["partial"] and y30["end"] == "2030-02-10" and y30["growth"] == -200 and y30["end_value"] == 2500
    assert y30["classes"] == {"Stocks": 2500}
    fy = yearly.compute(con, "fy")["rows"]
    assert [r["label"] for r in fy] == ["FY 2028-29", "FY 2029-30"]
    assert fy[0]["end_value"] == 1800 and fy[0]["money_added"] == 1400 and fy[0]["growth"] == 400
    assert fy[1]["start_value"] == 1800 and fy[1]["money_added"] == 700 and fy[1]["partial"]
    con.execute("DELETE FROM networth_daily")
    assert yearly.compute(con)["rows"] == []


def test_a_buy_filled_above_the_close_on_a_small_portfolio_is_a_price_move(monkeypatch):
    """Rs 3,000 of shares; Rs 10,000 more bought at the day's high, worth Rs 9,200 at the close: the portfolio's move
    net of new money is -27 % of the day before, but the class moved -6 % against what it held plus what was bought."""
    from finboard.analytics import verify
    rows = [{"date": "2020-08-28", "invested_value_p": 300000, "contributions_p": 300000, "by_class": {"Stocks": 300000}},
            {"date": "2020-08-31", "invested_value_p": 1220000, "contributions_p": 1300000, "by_class": {"Stocks": 1220000}}]
    monkeypatch.setattr(verify.store, "networth_daily", lambda con, *a: rows)
    monkeypatch.setattr(verify.store, "valuations", lambda con: [])
    monkeypatch.setattr(verify.store, "trades", lambda con, **k: [
        {"asset_class": "Stocks", "date": "2020-08-31", "type": "Buy", "amount": 10000.0}])
    assert [x["ok"] for x in verify.networth_jumps(None)] == [True]
    rows[1]["by_class"]["Stocks"] = rows[1]["invested_value_p"] = 700000          # a real glitch still fails
    assert [x["ok"] for x in verify.networth_jumps(None)][0] is False
