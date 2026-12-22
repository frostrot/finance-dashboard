"""Market prices for instruments (the fetchers are sources/prices.py; this module only stores by instrument id)."""
import datetime as dt
import json
import time

from . import entities as E


def _put(con, iid, date, price):
    con.execute("INSERT INTO price(instrument_id, date, price) VALUES(?,?,?) ON CONFLICT(instrument_id, date) DO UPDATE SET price=excluded.price",
                (iid, date, price))


def listed_symbols(con):
    """{instrument id: exchange symbol} for shares (listed, or unlisted until now) whose ISIN trades on the exchange."""
    from .market import _nse_master
    by_isin = {r.get("ISIN NUMBER"): r.get("SYMBOL") for r in _nse_master()}
    out = {}
    for iid, isin in con.execute("""SELECT id, isin FROM instrument WHERE asset_class IN ('Stocks','Unlisted') AND isin IS NOT NULL
                                    UNION SELECT a.instrument_id, a.alias FROM instrument_alias a JOIN instrument i ON i.id = a.instrument_id
                                    WHERE i.asset_class IN ('Stocks','Unlisted') AND a.kind = 'isin'""").fetchall():
        if by_isin.get(isin):
            out[iid] = by_isin[isin]
    return out


def classify(con):
    """Every traded instrument gets a pricing rule from config (manual prices, scheme codes, symbol overrides).

    An unlisted share whose ISIN starts trading (an IPO) becomes a listed stock priced by the market like any other: a
    manual price kept in config for it no longer applies. Its earlier manual prices stay as its price history."""
    c = E.cfg()
    listed = listed_symbols(con)
    for i in con.execute("SELECT * FROM instrument").fetchall():
        name, cls = i["name"], i["asset_class"]
        if cls == "Unlisted" and i["id"] in listed:
            con.execute("UPDATE instrument SET asset_class='Stocks', sub_class='equity' WHERE id=?", (i["id"],))
            cls = "Stocks"
        if name in c.get("manual_prices", {}) and not (cls == "Stocks" and i["id"] in listed):
            prov, sym = "manual", None
        elif cls == "Mutual Funds":
            prov, sym = "mfapi", i["amfi_code"] or str(c.get("mf_scheme_codes", {}).get(name, "") or i["symbol"] or "")
        elif cls == "Stocks":
            fallback = f"{listed[i['id']]}.NS" if i["id"] in listed else f"{name}.NS"
            prov, sym = "yahoo", c.get("yahoo_overrides", {}).get(name, i["symbol"] or fallback)
        else:
            continue
        con.execute("UPDATE instrument SET provider=?, symbol=? WHERE id=? AND (provider IS NOT ? OR symbol IS NOT ?)", (prov, sym, i["id"], prov, sym))


def held(con):
    return {r[0] for r in con.execute("""SELECT instrument_id FROM v_trades GROUP BY instrument_id HAVING ABS(SUM(signed_units)) > 1e-9""")}


BENCHMARK = {"amfi": "120716", "name": "Nifty 50 index fund"}       # config "benchmark" {amfi, name} picks another scheme


def benchmark(con):
    """Keep the comparison index fund's NAV history current (analytics/benchmark.py): the whole history the first time or
    after a gap, else the latest NAV."""
    from ..sources.prices import mfapi
    from .pipeline import set_state, transaction
    b = {**BENCHMARK, **(E.cfg().get("benchmark") or {})}
    pair = f"BENCH:{b['amfi']}"
    last = con.execute("SELECT MAX(date) FROM fx WHERE pair=?", (pair,)).fetchone()[0]
    recent = last and (dt.date.today() - dt.date.fromisoformat(last)).days <= 1
    if recent:
        return
    _, _, hist = mfapi(b["amfi"], full=not last or (dt.date.today() - dt.date.fromisoformat(last)).days > 4)
    with transaction(con):
        con.executemany("INSERT OR REPLACE INTO fx(pair, date, rate) VALUES(?,?,?)", [(pair, d, v) for d, v in hist.items() if v > 0])
        set_state(con, "benchmark", json.dumps({"pair": pair, "name": b["name"]}))


def refresh_live(con):
    from ..sources.prices import coingecko, ibja_gold_per_gram, mfapi, yahoo_chart
    from .pipeline import transaction
    c = E.cfg()
    today = dt.date.today().isoformat()
    errors, quotes = [], []
    with transaction(con):
        classify(con)
        ids = held(con)
        insts = [i for i in con.execute("SELECT * FROM instrument").fetchall() if i["id"] in ids]
    try:
        usdinr, _ = yahoo_chart("INR=X")
        quotes.append(("fx", "USDINR", today, usdinr))
    except Exception as e:
        errors.append(f"USDINR: {e}")
        r = con.execute("SELECT rate FROM fx WHERE pair='USDINR' ORDER BY date DESC LIMIT 1").fetchone()
        usdinr = r[0] if r else 84.0
    crypto = [i for i in insts if i["provider"] in ("crypto", "coingecko")]
    if crypto:
        cid = {c.get("coingecko_ids", {}).get(i["name"], i["name"].lower()): i["id"] for i in crypto}
        try:
            for k, px in coingecko(list(cid)).items():
                quotes.append(("px", cid[k], today, px))
        except Exception as e:
            errors.append(f"coingecko: {e}")
    gold = None
    for i in insts:
        try:
            p = i["provider"]
            if p == "yahoo":
                px, _ = yahoo_chart(i["symbol"])
                quotes.append(("px", i["id"], today, px))
            elif p == "yahoo_usd":
                px, _ = yahoo_chart(i["symbol"])
                quotes.append(("px", i["id"], today, px * usdinr))
            elif p == "mfapi" and (i["amfi_code"] or i["symbol"]):
                nav, d, _ = mfapi(i["amfi_code"] or i["symbol"])
                quotes.append(("px", i["id"], d, nav))
            elif p == "ibja":
                gold = gold or ibja_gold_per_gram()
                if gold:
                    quotes.append(("px", i["id"], today, gold * c.get("gold_grams_per_unit", 1)))
            elif p == "manual":
                quotes.append(("px", i["id"], today, float(c["manual_prices"][i["name"]])))
        except Exception as e:
            errors.append(f"{i['name']}: {e}")
        time.sleep(0.15)
    try:
        benchmark(con)
    except Exception as e:
        errors.append(f"benchmark: {e}")
    with transaction(con):                     # network outside the write transaction; writes in one short one
        for kind, k, d, v in quotes:
            if kind == "fx":
                con.execute("INSERT OR REPLACE INTO fx VALUES(?,?,?)", (k, d, v))
            else:
                _put(con, k, d, v)
    return errors


def backfill(con):
    from ..sources.prices import ibja_gold_per_gram, mfapi, yahoo_chart
    from .pipeline import transaction
    c = E.cfg()
    errors = []
    with transaction(con):
        classify(con)
    first = {r[0]: r[1] for r in con.execute("SELECT instrument_id, MIN(date) FROM trade GROUP BY 1")}
    try:
        _, fxh = yahoo_chart("INR=X", rng="10y")
        with transaction(con):
            con.executemany("INSERT OR REPLACE INTO fx VALUES('USDINR',?,?)", list(fxh.items()))
    except Exception as e:
        errors.append(f"USDINR hist: {e}")
    fx = sorted((r[0], r[1]) for r in con.execute("SELECT date, rate FROM fx WHERE pair='USDINR'"))

    def fx_on(d):
        best = 75.0
        for k, v in fx:
            if k > d:
                break
            best = v
        return best
    gold_hist = {}
    try:
        _, gb = yahoo_chart("GOLDBEES.NS", rng="10y", raw=False)
        g = ibja_gold_per_gram()
        if g and gb:
            k = g / gb[max(gb)]
            gold_hist = {d: v * k for d, v in gb.items()}
    except Exception as e:
        errors.append(f"gold hist: {e}")
    for i in con.execute("SELECT * FROM instrument").fetchall():
        p, sym, name = i["provider"], i["symbol"], i["name"]
        start = first.get(i["id"], "2000-01-01")
        try:
            hist = {}
            if p in ("yahoo", "yahoo_usd", "crypto"):
                s = sym if p != "crypto" else c.get("yahoo_overrides", {}).get(name, f"{name}-INR")
                _, hist = yahoo_chart(s, rng="10y")
                if p == "yahoo_usd":
                    hist = {d: v * fx_on(d) for d, v in hist.items()}
            elif p == "mfapi" and (i["amfi_code"] or sym):
                _, _, hist = mfapi(i["amfi_code"] or sym, full=True)
            elif p == "ibja":
                hist = gold_hist
            with transaction(con):
                con.executemany("INSERT OR REPLACE INTO price(instrument_id, date, price) VALUES(?,?,?)",
                                [(i["id"], d, v) for d, v in hist.items() if d >= start])
        except Exception as e:
            errors.append(f"{name} hist: {e}")
        time.sleep(0.2)
    return errors
