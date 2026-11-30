"""Price feeds. All free, keyless endpoints. Every fetcher fails soft: a dead feed keeps the last known price."""
from ..core.config import load_config
import datetime as dt
import json
import re
import time
from urllib.parse import quote

import requests

from ..core.db import ROOT, connect

UA = {"User-Agent": "Mozilla/5.0 (Macintosh) finboard/0.1"}
S = requests.Session()
S.headers.update(UA)


def cfg():
    return load_config()


# ---------------------------------------------------------------- providers
def yahoo_chart(symbol, rng="5d", interval="1d", raw=True):
    """Returns (latest, {date: close}). Yahoo closes are split-adjusted; with raw=True we undo that
    using Yahoo's own split events, so each historical price is what the share actually traded at."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}"
    r = S.get(url, params={"range": rng, "interval": interval, "events": "split"}, timeout=20)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    ts = res.get("timestamp") or []
    closes = res["indicators"]["quote"][0].get("close") or []
    splits = sorted((int(t), s["numerator"] / s["denominator"])
                    for t, s in (res.get("events", {}).get("splits") or {}).items() if s.get("denominator"))
    hist = {}
    for t, c in zip(ts, closes):
        if c is not None:
            f = 1.0
            if raw:
                for st, sf in splits:
                    if st > t:
                        f *= sf
            hist[dt.datetime.utcfromtimestamp(t + 19800).date().isoformat()] = float(c) * f  # IST date
    return float(res["meta"]["regularMarketPrice"]), hist


def mfapi(code, full=False):
    url = f"https://api.mfapi.in/mf/{code}" + ("" if full else "/latest")
    d = S.get(url, timeout=30).json()["data"]
    hist = {dt.datetime.strptime(x["date"], "%d-%m-%Y").date().isoformat(): float(x["nav"]) for x in d}
    latest = max(hist)
    return hist[latest], latest, hist


def coingecko(ids):
    r = S.get("https://api.coingecko.com/api/v3/simple/price",
              params={"ids": ",".join(ids), "vs_currencies": "inr"}, timeout=20)
    r.raise_for_status()
    return {k: v["inr"] for k, v in r.json().items()}


def ibja_gold_per_gram():
    h = S.get("https://ibjarates.com/", timeout=20).text
    m = re.search(r'id="GoldRatesCompare999"[^>]*>\s*([\d,]+)', h)
    return float(m.group(1).replace(",", "")) if m else None


# ---------------------------------------------------------------- registry
def classify_assets(con):
    """Make sure every traded asset has a pricing rule."""
    c = cfg()
    rows = con.execute("SELECT DISTINCT asset, asset_class FROM trades").fetchall()
    for r in rows:
        a, cls = r["asset"], r["asset_class"]
        if con.execute("SELECT 1 FROM assets WHERE asset=?", (a,)).fetchone():
            continue
        if a in c["manual_prices"]:
            prov, sym = "manual", None
        elif cls == "Mutual Funds":
            prov, sym = "mfapi", str(c["mf_scheme_codes"].get(a, ""))
        elif cls == "US Stocks":
            prov, sym = "yahoo_usd", a
        elif cls == "Crypto":
            prov, sym = "crypto", a
        elif cls == "Gold":
            prov, sym = "ibja", None
        elif cls == "PPF":
            prov, sym = "ppf", None
        else:
            prov, sym = "yahoo", c["yahoo_overrides"].get(a, f"{a}.NS")
        con.execute("INSERT INTO assets(asset,asset_class,provider,symbol) VALUES(?,?,?,?)", (a, cls, prov, sym))
    con.commit()


def _put(con, asset, date, price):
    con.execute("INSERT INTO prices(asset,date,price) VALUES(?,?,?) ON CONFLICT(asset,date) DO UPDATE SET price=excluded.price",
                (asset, date, price))


def held_assets(con):
    """Assets with a non-zero position right now (only these need live prices)."""
    q = """SELECT asset, SUM(CASE WHEN type IN ('Sell') THEN -units WHEN type='Interest' THEN 0 ELSE units END) u
           FROM trades GROUP BY asset HAVING ABS(u) > 1e-9"""
    return {r["asset"] for r in con.execute(q)}


def refresh_live(con=None):
    """Fast path, every few minutes: latest price for each currently-held asset."""
    con = con or connect()
    classify_assets(con)
    c = cfg()
    today = dt.date.today().isoformat()
    held = held_assets(con)
    assets = [r for r in con.execute("SELECT * FROM assets") if r["asset"] in held]
    errors = []

    # FX first: US stocks depend on it.
    try:
        usdinr, _ = yahoo_chart("INR=X")
        con.execute("INSERT OR REPLACE INTO fx VALUES('USDINR',?,?)", (today, usdinr))
    except Exception as e:  # noqa
        errors.append(f"USDINR: {e}")
        r = con.execute("SELECT rate FROM fx WHERE pair='USDINR' ORDER BY date DESC LIMIT 1").fetchone()
        usdinr = r["rate"] if r else 84.0

    crypto = [a for a in assets if a["provider"] == "crypto"]
    if crypto:
        ids = {c["coingecko_ids"].get(a["asset"], a["asset"].lower()): a["asset"] for a in crypto}
        try:
            for cid, px in coingecko(list(ids)).items():
                _put(con, ids[cid], today, px)
        except Exception as e:  # fall back to yahoo
            errors.append(f"coingecko: {e}")
            for a in crypto:
                try:
                    px, _ = yahoo_chart(c["yahoo_overrides"].get(a["asset"], f"{a['asset']}-INR"))
                    _put(con, a["asset"], today, px)
                except Exception as e2:
                    errors.append(f"{a['asset']}: {e2}")

    gold = None
    for a in assets:
        try:
            p = a["provider"]
            if p == "yahoo":
                px, _ = yahoo_chart(a["symbol"])
                _put(con, a["asset"], today, px)
            elif p == "yahoo_usd":
                px, _ = yahoo_chart(a["symbol"])
                _put(con, a["asset"], today, px * usdinr)
            elif p == "mfapi" and a["symbol"]:
                nav, d, _ = mfapi(a["symbol"])
                _put(con, a["asset"], d, nav)
            elif p == "ibja":
                gold = gold or ibja_gold_per_gram()
                if gold:
                    _put(con, a["asset"], today, gold * c.get("gold_grams_per_unit", 1))
            elif p == "manual":
                _put(con, a["asset"], today, float(c["manual_prices"][a["asset"]]))
        except Exception as e:
            errors.append(f"{a['asset']}: {e}")
        time.sleep(0.15)
    con.commit()
    return errors


def backfill_history(con=None):
    """Slow path, daily: full daily price history so the net-worth curve uses real past prices."""
    con = con or connect()
    classify_assets(con)
    c = cfg()
    errors = []
    first = {r["asset"]: r["d"] for r in con.execute("SELECT asset, MIN(date) d FROM trades GROUP BY asset")}

    try:
        _, fxh = yahoo_chart("INR=X", rng="10y")
        con.executemany("INSERT OR REPLACE INTO fx VALUES('USDINR',?,?)", list(fxh.items()))
    except Exception as e:
        errors.append(f"USDINR hist: {e}")
    fx = {r["date"]: r["rate"] for r in con.execute("SELECT date, rate FROM fx WHERE pair='USDINR'")}

    def fx_on(d):
        ks = [k for k in fx if k <= d]
        return fx[max(ks)] if ks else 75.0

    # gold proxy: GOLDBEES scaled to IBJA per-gram
    gold_hist = {}
    try:
        _, gb = yahoo_chart("GOLDBEES.NS", rng="10y", raw=False)
        g = ibja_gold_per_gram()
        if g and gb:
            k = g / gb[max(gb)]
            gold_hist = {d: v * k for d, v in gb.items()}
    except Exception as e:
        errors.append(f"gold hist: {e}")

    for a in con.execute("SELECT * FROM assets").fetchall():
        p, sym, name = a["provider"], a["symbol"], a["asset"]
        start = first.get(name, "2000-01-01")
        try:
            hist = {}
            if p in ("yahoo", "yahoo_usd", "crypto"):
                s = sym if p != "crypto" else c["yahoo_overrides"].get(name, f"{name}-INR")
                _, hist = yahoo_chart(s, rng="10y")
                if p == "yahoo_usd":
                    hist = {d: v * fx_on(d) for d, v in hist.items()}
            elif p == "mfapi" and sym:
                _, _, hist = mfapi(sym, full=True)
            elif p == "ibja":
                hist = gold_hist
            rows = [(name, d, v) for d, v in hist.items() if d >= start]
            con.executemany("INSERT OR REPLACE INTO prices(asset,date,price) VALUES(?,?,?)", rows)
        except Exception as e:
            errors.append(f"{name} hist: {e}")
        time.sleep(0.2)
    con.commit()
    return errors
