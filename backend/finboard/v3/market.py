"""Instrument resolution and market prices for v3 (ports of v2 resolve_mf / SymbolMap / price_on / split_events onto
instrument ids). Network access only for public price/master data, cached in price / split_event / data/ref."""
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
    if not f.exists() or time.time() - f.stat().st_mtime > 7 * 86400:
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
            dates = [dt.datetime.utcfromtimestamp(int(t)).date().isoformat() for t in ev]
        except Exception:
            dates = []
        now = dt.datetime.now().isoformat(timespec="seconds")
        con.execute("INSERT OR REPLACE INTO split_event(instrument_id, date, checked) VALUES(?, '', ?)", (iid, now))
        con.executemany("INSERT OR IGNORE INTO split_event(instrument_id, date, checked) VALUES(?,?,?)", [(iid, d, now) for d in dates])
    return [D(r[0]) for r in con.execute("SELECT date FROM split_event WHERE instrument_id=? AND date GLOB '[0-9]*'", (iid,))]
