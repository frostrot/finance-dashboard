"""Instrument resolution and market prices (resolve_mf, SymbolMap, price_on, split_events, feed calibration) on
instrument ids. Network access only for public price/master data, cached in price / split_event / data/ref."""
import csv
import datetime as dt
import io
import re
import time

from . import entities as E
from ..core.config import ROOT

D = dt.date.fromisoformat


def _tokens(s):
    stop = {"fund", "direct", "plan", "growth", "option", "mutual", "regular", "the", "of", "india", "dir", "gr", "g"}
    s = re.sub(r"\b(mid|small|large|multi|flexi|micro)\s*-?\s*cap\b", r"\1cap", s.lower())
    s = s.replace("large & midcap", "largeandmidcap").replace("large and midcap", "largeandmidcap")
    return {w for w in re.findall(r"[a-z0-9]+", s) if w not in stop}


def resolve_mf(con, hint, amfi=None, plan=None, isin=None):
    """Fund name / AMFI code / ISIN -> instrument id (plan-aware; new funds registered with their AMFI code)."""
    c = E.cfg()
    if isin:
        r = con.execute("SELECT instrument_id FROM instrument_alias WHERE alias=?", (isin,)).fetchone()
        if r:
            return r[0]
    if amfi:
        r = con.execute("SELECT id FROM instrument WHERE amfi_code=?", (str(amfi),)).fetchone()
        if r:
            return r[0]
    for alias, target in c.get("mf_aliases", {}).items():
        if alias.lower() in hint.lower():
            return E.instrument(con, target, "Mutual Funds")
    r = E.find_instrument(con, hint)
    if r:
        return r
    is_regular = bool(plan and plan.lower().startswith("reg")) or bool(re.search(r"\bregular\b", hint, re.I))
    ht = _tokens(hint)
    best, score = None, 0.0
    for iid, name in con.execute("SELECT id, name FROM instrument WHERE asset_class='Mutual Funds' ORDER BY id"):
        if bool(re.search(r"\(Regular\)", name)) != is_regular:
            continue
        kt = _tokens(name)
        s = len(ht & kt) / max(1, len(kt | ht))
        if s > score:
            best, score = iid, s
    if best and score >= 0.85:
        return best
    base = re.sub(r"(?i)\s*[-–]?\s*(direct|regular)\b.*$", "", hint).strip()
    code = amfi
    if not code:
        try:
            from ..sources.prices import S
            variants = {base, re.sub(r"(?i)\b(mid|small|large|multi|flexi|micro) cap\b", r"\1cap", base),
                        re.sub(r"(?i)\b(mid|small|large|multi|flexi|micro)cap\b", r"\1 Cap", base)}
            res, seen = [], set()
            for q in variants:
                for x in S.get("https://api.mfapi.in/mf/search", params={"q": q}, timeout=20).json():
                    if x["schemeCode"] not in seen:
                        seen.add(x["schemeCode"])
                        res.append(x)
            want = "regular" if is_regular else "direct"
            res = [x for x in res if want in x["schemeName"].lower() and "growth" in x["schemeName"].lower()
                   and not re.search("idcw|dividend|bonus", x["schemeName"], re.I)]
            sim = lambda x: len(_tokens(x["schemeName"]) & ht) / max(1, len(_tokens(x["schemeName"]) | ht))
            res.sort(key=lambda x: -sim(x))
            if res and sim(res[0]) >= 0.5:
                code = res[0]["schemeCode"]
        except Exception:
            pass
    if code:
        r = con.execute("SELECT id FROM instrument WHERE amfi_code=?", (str(code),)).fetchone()
        if r:
            return r[0]
    name = base.title() + (" (Regular)" if is_regular else "")
    return E.instrument(con, name, "Mutual Funds", "mfapi", str(code or ""), isin=isin, amfi=code)


# ---------------------------------------------------------------- ISIN -> NSE symbol
REF = ROOT / "data" / "ref"


def _nse_master():
    REF.mkdir(parents=True, exist_ok=True)
    f = REF / "EQUITY_L.csv"
    if not f.exists() or time.time() - f.stat().st_mtime > 86400:      # daily: a listing (IPO) is picked up the day it trades
        try:
            from ..sources.prices import S
            r = S.get("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv", timeout=30)
            if r.ok and "ISIN" in r.text[:300]:
                f.write_text(r.text)
        except Exception:
            pass
    rows = list(csv.DictReader(io.StringIO(f.read_text()))) if f.exists() else []
    return [{k.strip(): v.strip() for k, v in r.items()} for r in rows]


def _norm_name(n):
    n = re.split(r"#|-NEW|\bNEW EQUITY|\bEQUITY SHARES|\bEQ\b|\bEQUITY\b", n.upper())[0]
    stop = {"LIMITED", "LTD", "THE", "OF", "AND", "&", "CORPORATION", "CORP", "COMPANY", "INDIA", "CO"}
    return {w for w in re.findall(r"[A-Z0-9]+", n) if w not in stop}


class SymbolMap:
    _cache = None

    def __init__(self, con):
        if SymbolMap._cache is None:
            SymbolMap._cache = _nse_master()
        self.rows = SymbolMap._cache
        self.by_isin = {r["ISIN NUMBER"]: r["SYMBOL"] for r in self.rows}
        c = E.cfg()
        rev = {v.replace(".NS", ""): k for k, v in c.get("yahoo_overrides", {}).items() if v.endswith(".NS")}
        self.alias = {**rev, **c.get("symbol_aliases", {})}
        self.isin_aliases = c.get("isin_aliases", {})

    def resolve(self, isin, name):
        if isin in self.isin_aliases:
            return self.isin_aliases[isin]
        sym = self.by_isin.get(isin)
        if not sym:
            nt = _norm_name(name or "")
            best, score = None, 0
            for r in self.rows:
                rt = _norm_name(r["NAME OF COMPANY"])
                s = len(nt & rt) / max(1, len(nt | rt))
                if s > score:
                    best, score = r["SYMBOL"], s
            sym = best if score >= 0.6 else None
        if not sym:
            return None
        return self.alias.get(sym, sym)


# ---------------------------------------------------------------- prices
_FETCHED = set()


def price_on(con, iid, date, window=7):
    """Price within `window` days before `date` (fetched once from the provider if the cache has none)."""
    lo = (D(date) - dt.timedelta(days=window)).isoformat()
    q = "SELECT price FROM price WHERE instrument_id=? AND date<=? AND date>=? ORDER BY date DESC LIMIT 1"
    r = con.execute(q, (iid, date, lo)).fetchone()
    if r:
        return r[0]
    inst = E.instrument_row(con, iid)
    if not inst or iid in _FETCHED:
        return None
    _FETCHED.add(iid)                                          # one fetch attempt per instrument per process
    try:
        from ..sources.prices import yahoo_chart, mfapi
        if inst["asset_class"] == "Mutual Funds":
            if not inst["amfi_code"] and not inst["symbol"]:
                return None
            _, _, hist = mfapi(inst["amfi_code"] or inst["symbol"], full=True)
        else:
            sym = inst["symbol"] or f"{inst['name']}.NS"
            if inst["asset_class"] == "Crypto":
                sym = E.cfg().get("yahoo_overrides", {}).get(inst["name"], f"{inst['name']}-INR")
            _, hist = yahoo_chart(sym, rng="10y")
            if inst["provider"] == "yahoo_usd":                # the cache is in rupees (store/prices.py does the same)
                from .store import fx_rate
                hist = {d: v * fx_rate(con, "USD", d) for d, v in hist.items() if fx_rate(con, "USD", d)}
        con.executemany("INSERT OR IGNORE INTO price(instrument_id, date, price) VALUES(?,?,?)", [(iid, d, v) for d, v in hist.items()])
    except Exception:
        return None
    r = con.execute(q, (iid, date, lo)).fetchone()
    return r[0] if r else None


def split_events(con, iid):
    """Split dates from Yahoo, cached in split_event (a '' row marks 'checked')."""
    if not con.execute("SELECT 1 FROM split_event WHERE instrument_id=? AND date=''", (iid,)).fetchone():
        inst = E.instrument_row(con, iid)
        dates = []
        try:
            from ..sources.prices import S
            from urllib.parse import quote
            sym = (inst["symbol"] if inst else None) or f"{inst['name']}.NS"
            r = S.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym)}",
                      params={"range": "10y", "interval": "1mo", "events": "split"}, timeout=20).json()
            ev = (r["chart"]["result"][0].get("events") or {}).get("splits") or {}
            dates = [dt.datetime.fromtimestamp(int(t), dt.timezone.utc).date().isoformat() for t in ev]
        except Exception:
            dates = []
        now = dt.datetime.now().isoformat(timespec="seconds")
        con.execute("INSERT OR REPLACE INTO split_event(instrument_id, date, checked) VALUES(?, '', ?)", (iid, now))
        con.executemany("INSERT OR IGNORE INTO split_event(instrument_id, date, checked) VALUES(?,?,?)", [(iid, d, now) for d in dates])
    return [D(r[0]) for r in con.execute("SELECT date FROM split_event WHERE instrument_id=? AND date GLOB '[0-9]*'", (iid,))]


def calibrate_feeds(con, tol=0.04, min_gap=0.05, min_fills=2):
    """Feed-to-fill calibration (networth_jumps). For each market-priced instrument, fills (Buy/Sell at a real price)
    are compared with the feed price of that day. Consecutive fills whose fill/feed ratio agrees (within `tol`, wider
    for large factors) form a stretch. A stretch of >= `min_fills` fills whose ratio is off by >= `min_gap` means the
    feed misses a corporate action (bonus, rights, demerger) for that period: the feed is scaled by the stretch's
    median ratio over the holding period that contains the stretch (from the day the position opened to the day it
    went flat), never past a neighbouring stretch or a known split. A single odd fill is never used."""
    import math
    import statistics
    before = con.execute("SELECT COUNT(*), TOTAL(factor * length(date_from || date_to)) FROM price_factor").fetchone()[:]
    con.execute("DELETE FROM price_factor")
    n = 0
    for (iid,) in con.execute("""SELECT DISTINCT t.instrument_id FROM trade t JOIN instrument i ON i.id = t.instrument_id
                                 WHERE i.asset_class IN ('Stocks','US Stocks','Unlisted','Gold')""").fetchall():
        trades = con.execute("SELECT date, type, units, price, origin FROM trade WHERE instrument_id=? ORDER BY date, id", (iid,)).fetchall()
        fills = []
        for t in trades:
            if t["type"] not in ("Buy", "Sell", "SIP") or not t["price"] or t["origin"] in ("assert", "cas_adjust", "inferred", "pending"):
                continue
            feed = con.execute("""SELECT price FROM price WHERE instrument_id=? AND date<=? AND date>=date(?, '-5 day')
                                  ORDER BY date DESC LIMIT 1""", (iid, t["date"], t["date"])).fetchone()
            if feed and feed[0] > 0:
                fills.append((t["date"], t["price"] / feed[0]))
        groups = []
        for d, r in fills:
            if groups:
                m = statistics.median(x for _, x in groups[-1])
                if abs(r / m - 1) <= tol + 0.05 * min(1.0, abs(math.log(m))):
                    groups[-1].append((d, r))
                    continue
            groups.append([(d, r)])
        # holding periods: [open date, flat date]
        periods, held, start = [], 0.0, None
        for t in trades:
            u = -t["units"] if t["type"] == "Sell" else (0 if t["type"] == "Interest" else t["units"])
            if held <= 1e-9 and held + u > 1e-9:
                start = t["date"]
            held += u
            if start and held <= 1e-9:
                periods.append((start, t["date"]))
                start = None
        if start:
            periods.append((start, "9999-12-31"))
        splits = [r[0] for r in con.execute("SELECT date FROM split_event WHERE instrument_id=? AND date GLOB '[0-9]*' ORDER BY date", (iid,))]
        for k, g in enumerate(groups):
            m = statistics.median(x for _, x in g)
            if len(g) < min_fills or abs(m - 1) < min_gap:
                continue
            lo = min((p[0] for p in periods if p[0] <= g[0][0] <= p[1]), default=g[0][0])
            hi = max((p[1] for p in periods if p[0] <= g[-1][0] <= p[1]), default=g[-1][0])
            if k:
                lo = max(lo, (D(groups[k - 1][-1][0]) + dt.timedelta(days=1)).isoformat())
            if k + 1 < len(groups):
                hi = min(hi, (D(groups[k + 1][0][0]) - dt.timedelta(days=1)).isoformat())
            prev = [s for s in splits if s <= g[0][0]]
            nxt = next((s for s in splits if s > g[-1][0]), None)
            if prev and prev[-1] > lo:
                lo = prev[-1]
            if nxt and nxt <= hi:
                hi = (D(nxt) - dt.timedelta(days=1)).isoformat()
            con.execute("INSERT OR REPLACE INTO price_factor VALUES(?,?,?,?,?)", (iid, lo, hi, round(m, 6), len(g)))
            n += 1
    after = con.execute("SELECT COUNT(*), TOTAL(factor * length(date_from || date_to)) FROM price_factor").fetchone()[:]
    return {"stretches": n, "changed": before != after}
