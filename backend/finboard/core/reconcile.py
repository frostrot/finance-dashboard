"""Gmail-as-source-of-truth reconciliation.

Email evidence (CDSL demat movements, MF allotments) is matched against the trade ledger:
  match            -> linked, nothing changes
  unit disparity   -> email wins: the ledger trade is corrected (only when the match is unambiguous)
  no ledger trade  -> trade added from email (priced at that day's close / NAV)
  corporate action -> split/bonus credits recorded at nil cost (detected via exchange split events)
  demat transfer   -> debit in one demat + credit in another of the same ISIN/qty: ignored
  ambiguous        -> status 'review' (shown on the Pipeline tab), never auto-edited
A ledger trade with no email is kept: emails may have been deleted, absence is not evidence.
"""
from .config import load_config
import csv
import datetime as dt
import io
import json
import re
import time

from .db import ROOT
from .ingest import resolve_mf

REF = ROOT / "data" / "ref"
D = dt.date.fromisoformat


def cfg():
    return load_config()


# ---------------------------------------------------------------- ISIN -> NSE symbol
def _nse_master():
    REF.mkdir(parents=True, exist_ok=True)
    f = REF / "EQUITY_L.csv"
    if not f.exists() or time.time() - f.stat().st_mtime > 7 * 86400:
        from ..sources.prices import S
        r = S.get("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv", timeout=30)
        if r.ok and "ISIN" in r.text[:300]:
            f.write_text(r.text)
    rows = list(csv.DictReader(io.StringIO(f.read_text()))) if f.exists() else []
    return [{k.strip(): v.strip() for k, v in r.items()} for r in rows]


def _norm_name(n):
    n = re.split(r"#|-NEW|\bNEW EQUITY|\bEQUITY SHARES|\bEQ\b|\bEQUITY\b", n.upper())[0]
    stop = {"LIMITED", "LTD", "THE", "OF", "AND", "&", "CORPORATION", "CORP", "COMPANY", "INDIA", "CO"}
    return {w for w in re.findall(r"[A-Z0-9]+", n) if w not in stop}


class SymbolMap:
    def __init__(self, con):
        self.rows = _nse_master()
        self.by_isin = {r["ISIN NUMBER"]: r["SYMBOL"] for r in self.rows}
        rev = {v.replace(".NS", ""): k for k, v in cfg().get("yahoo_overrides", {}).items() if v.endswith(".NS")}
        self.alias = {**rev, **cfg().get("symbol_aliases", {})}          # current NSE symbol -> ledger name
        self.ledger = {r["asset"] for r in con.execute("SELECT DISTINCT asset FROM trades WHERE asset_class IN ('Stocks','Unlisted')")}

    def resolve(self, isin, name):
        if isin in cfg().get("isin_aliases", {}):
            return cfg()["isin_aliases"][isin]
        sym = self.by_isin.get(isin)
        if not sym:                                  # old ISIN (pre split/merger): match on company name
            nt = _norm_name(name)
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


# ---------------------------------------------------------------- prices for added trades
def price_on(con, asset, cls, date, symbol=None):
    r = con.execute("SELECT price FROM prices WHERE asset=? AND date<=? AND date>=? ORDER BY date DESC LIMIT 1",
                    (asset, date, (D(date) - dt.timedelta(days=7)).isoformat())).fetchone()
    if r:
        return r["price"]
    try:
        from ..sources.prices import yahoo_chart, mfapi
        if cls == "Mutual Funds":
            code = symbol or (con.execute("SELECT symbol FROM assets WHERE asset=?", (asset,)).fetchone() or {"symbol": None})["symbol"]
            if not code:
                return None
            _, _, hist = mfapi(code, full=True)
        else:
            sym = symbol or (con.execute("SELECT symbol FROM assets WHERE asset=?", (asset,)).fetchone() or {"symbol": f"{asset}.NS"})["symbol"]
            _, hist = yahoo_chart(sym, rng="10y")
        con.executemany("INSERT OR IGNORE INTO prices(asset,date,price) VALUES(?,?,?)", [(asset, d, v) for d, v in hist.items()])
        ks = [d for d in hist if d <= date and d >= (D(date) - dt.timedelta(days=7)).isoformat()]
        return hist[max(ks)] if ks else None
    except Exception:
        return None


def split_events(con, asset):
    sym = (con.execute("SELECT symbol FROM assets WHERE asset=?", (asset,)).fetchone() or {"symbol": f"{asset}.NS"})["symbol"]
    try:
        from ..sources.prices import S
        from urllib.parse import quote
        r = S.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym)}",
                  params={"range": "10y", "interval": "1mo", "events": "split"}, timeout=20).json()
        ev = (r["chart"]["result"][0].get("events") or {}).get("splits") or {}
        return [dt.datetime.utcfromtimestamp(int(t)).date() for t in ev]
    except Exception:
        return []


def window_pass(con, mark):
    """Short-term trades (buy D, sell D+1..5) make per-day windows disagree even when the books are right.
    Re-check 'review' demat items as clusters: if demat net == ledger net over the cluster's span, it's consistent."""
    rows = [dict(r) for r in con.execute("SELECT * FROM evidence WHERE kind='demat' AND status='review' ORDER BY asset, date")]
    clusters, cur = [], []
    for r in rows:
        if cur and (r["asset"] != cur[-1]["asset"] or (D(r["date"]) - D(cur[-1]["date"])).days > 10):
            clusters.append(cur)
            cur = []
        cur.append(r)
    if cur:
        clusters.append(cur)
    for cl in clusters:
        ev_net = sum(r["units"] if r["direction"] == "credit" else -r["units"] for r in cl)
        lo, hi = (D(cl[0]["date"]) - dt.timedelta(days=6)).isoformat(), (D(cl[-1]["date"]) + dt.timedelta(days=2)).isoformat()
        led = con.execute("""SELECT COALESCE(SUM(CASE WHEN type='Sell' THEN -units ELSE units END),0) n FROM trades
                             WHERE asset=? AND date BETWEEN ? AND ? AND type IN ('Buy','Sell','SIP')""", (cl[0]["asset"], lo, hi)).fetchone()["n"]
        if abs(led - ev_net) < 1e-6:
            for r in cl:
                con.execute("UPDATE evidence SET status='matched', note=? WHERE id=?",
                            (f"consistent over {lo}..{hi}: demat net {ev_net:g} = ledger net {led:g}", r["id"]))


# ---------------------------------------------------------------- main
def run(con):
    stats = {}
    smap = None
    pending = [dict(r) for r in con.execute("SELECT * FROM evidence WHERE status IS NULL ORDER BY date, id")]
    if not pending:
        return "nothing pending"
    used = set()
    for r in con.execute("SELECT trade_ids FROM evidence WHERE trade_ids IS NOT NULL"):
        used.update(int(x) for x in r["trade_ids"].split(",") if x)
    splits_cache = {}

    def mark(ev, status, ids=(), note=None, asset=None):
        con.execute("UPDATE evidence SET status=?, trade_ids=?, note=?, asset=COALESCE(?,asset) WHERE id=?",
                    (status, ",".join(map(str, ids)) or None, note, asset, ev["id"]))
        used.update(ids)
        stats[status] = stats.get(status, 0) + 1

    def add_trade(ev, asset, cls, typ, units, price, amount, source, note):
        cur = con.execute("INSERT OR IGNORE INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox)"
                          " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                          (ev["date"], cls, asset, typ, units, price, amount, ev.get("platform"), source, ev["source_ref"], ev["mailbox"]))
        if cur.rowcount:
            mark(ev, "added", [cur.lastrowid], note, asset)
            return
        # the very same trade is already recorded (two evidence rows describing one movement, e.g. a repeated line in one
        # mail): link to it rather than abort the whole resolve step, which stops every later step from running
        t = con.execute("SELECT id FROM trades WHERE source=? AND source_ref=? AND asset=? AND type=? AND units=? AND amount=?",
                        (source, ev["source_ref"], asset, typ, units, amount)).fetchone()
        mark(ev, "matched", [t["id"]] if t else [], "already recorded", asset)

    # ---- demat: group same-day movements per asset first (splits = debit old ISIN + credit new ISIN)
    demat = [e for e in pending if e["kind"] == "demat"]
    if demat:
        smap = SymbolMap(con)
    for ev in demat:
        ev["asset"] = smap.resolve(ev["isin"], ev["asset_hint"])
    # transfers between demat accounts
    for a in demat:
        if a.get("_done") or not a["asset"]:
            continue
        for b in demat:
            if b is a or b.get("_done") or b["asset"] != a["asset"] or b["demat"] == a["demat"]:
                continue
            if a["direction"] != b["direction"] and abs(a["units"] - b["units"]) < 1e-6 and abs((D(a["date"]) - D(b["date"])).days) <= 7:
                mark(a, "transfer", note=f"moved between demats {a['demat']}/{b['demat']}", asset=a["asset"])
                mark(b, "transfer", note=f"moved between demats {a['demat']}/{b['demat']}", asset=b["asset"])
                a["_done"] = b["_done"] = True
                break
    by_day = {}
    for ev in demat:
        if not ev.get("_done") and ev["asset"]:
            by_day.setdefault((ev["asset"], ev["date"], ev["demat"]), []).append(ev)

    for (asset, date, _), evs in sorted(by_day.items(), key=lambda x: x[0][1]):
        isins = {e["isin"] for e in evs}
        net = sum(e["units"] if e["direction"] == "credit" else -e["units"] for e in evs)
        cls = (con.execute("SELECT asset_class FROM trades WHERE asset=? LIMIT 1", (asset,)).fetchone() or {"asset_class": "Stocks"})["asset_class"]
        lo, hi = (D(date) - dt.timedelta(days=10)).isoformat(), (D(date) + dt.timedelta(days=10)).isoformat()
        ca_ledger = con.execute("SELECT id FROM trades WHERE asset=? AND type IN ('Split','Bonus') AND date BETWEEN ? AND ?", (asset, lo, hi)).fetchall()
        if asset not in splits_cache:
            splits_cache[asset] = split_events(con, asset)
        near_split = any(abs((s - D(date)).days) <= 10 for s in splits_cache[asset])
        w0, w1 = (D(date) - dt.timedelta(days=6)).isoformat(), (D(date) + dt.timedelta(days=2)).isoformat()
        has_trades = con.execute("SELECT 1 FROM trades WHERE asset=? AND type IN ('Buy','SIP','Sell') AND date BETWEEN ? AND ?",
                                 (asset, w0, w1)).fetchone()
        if len(isins) > 1 or ca_ledger or (near_split and not has_trades and all(e["direction"] == "credit" for e in evs)):
            # corporate action
            if ca_ledger:
                for e in evs:
                    mark(e, "corporate", [r["id"] for r in ca_ledger], "split/bonus already in ledger", asset)
            elif net > 0:
                cur = con.execute("INSERT INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox)"
                                  " VALUES(?,?,?,?,?,0,0,?,?,?,?)", (date, cls, asset, "Bonus" if len(isins) == 1 else "Split",
                                                                      net, None, "gmail:cdsl", evs[0]["source_ref"], evs[0]["mailbox"]))
                for e in evs:
                    mark(e, "corporate", [cur.lastrowid], f"recorded {'bonus' if len(isins) == 1 else 'split'} of {net:g} at nil cost", asset)
            else:
                for e in evs:
                    mark(e, "corporate", note="ISIN change, no net units", asset=asset)
            continue

        for ev in evs:
            typ = "Buy" if ev["direction"] == "credit" else "Sell"
            # trades settle into demat T+1: look back 6 days, forward 2
            w0, w1 = (D(date) - dt.timedelta(days=6)).isoformat(), (D(date) + dt.timedelta(days=2)).isoformat()
            cands = [dict(r) for r in con.execute(
                "SELECT * FROM trades WHERE asset=? AND date BETWEEN ? AND ? AND type IN ('Buy','Sell','SIP') ORDER BY date DESC",
                (asset, w0, w1)) if r["id"] not in used]
            same = [t for t in cands if (t["type"] == "Sell") == (typ == "Sell")]
            opp = [t for t in cands if (t["type"] == "Sell") != (typ == "Sell")]
            if same and opp:                       # intraday mix: compare net delivery
                n = sum(t["units"] for t in same) - sum(t["units"] for t in opp)
                ids = [t["id"] for t in same + opp]
                if abs(n - ev["units"]) < 1e-6:
                    mark(ev, "matched", ids, "net of intraday trades", asset)
                else:
                    mark(ev, "review", note=f"intraday window: ledger net {n:g} vs demat {ev['units']:g}", asset=asset)
                continue
            if same:
                got, ids = 0.0, []
                for t in same:
                    got += t["units"]
                    ids.append(t["id"])
                    if got >= ev["units"] - 1e-6:
                        break
                if abs(got - ev["units"]) < 1e-6:
                    mark(ev, "matched", ids, asset=asset)
                elif len(same) == 1:
                    t = same[0]
                    px = t["price"] or (t["amount"] / t["units"] if t["units"] else 0)
                    con.execute("UPDATE trades SET units=?, amount=?, source=source||'+gmail' WHERE id=?",
                                (ev["units"], ev["units"] * px, t["id"]))
                    mark(ev, "adjusted", [t["id"]], f"units {t['units']:g} -> {ev['units']:g} (CDSL)", asset)
                else:
                    mark(ev, "review", note=f"ledger {got:g} vs demat {ev['units']:g} across {len(same)} trades", asset=asset)
                continue
            px = price_on(con, asset, cls, date)
            if px is None:
                mark(ev, "review", note="no ledger trade and no market price to add one", asset=asset)
                continue
            add_trade(ev, asset, cls, typ, ev["units"], px, ev["units"] * px, "gmail:cdsl",
                      f"missing in sheet; priced at close {px:,.2f}")

    for ev in demat:
        if not ev["asset"]:
            mark(ev, "unresolved", note=f"no NSE symbol for {ev['isin']} {ev['asset_hint'][:40]}")
    window_pass(con, mark)

    # ---- mutual funds
    seen_mf = [(r["asset"], r["date"], r["units"], r["amount"]) for r in con.execute(
        "SELECT asset, date, units, amount FROM evidence WHERE kind='mf' AND status IS NOT NULL AND asset IS NOT NULL")]
    for ev in [e for e in pending if e["kind"] == "mf"]:
        asset = resolve_mf(con, ev["asset_hint"], plan=ev["plan"])
        twin = next((x for x in seen_mf if x[0] == asset and abs((D(x[1]) - D(ev["date"])).days) <= 5 and
                     ((ev["units"] and x[2] and abs(x[2] - ev["units"]) <= 0.005 * ev["units"]) or
                      (ev["amount"] and x[3] and abs(x[3] - ev["amount"]) <= 1))), None)
        if twin:
            mark(ev, "duplicate", note="same allotment already seen in another email", asset=asset)
            continue
        seen_mf.append((asset, ev["date"], ev["units"], ev["amount"]))
        sym = (con.execute("SELECT symbol FROM assets WHERE asset=?", (asset,)).fetchone() or {"symbol": None})["symbol"]
        typ = "Sell" if ev["direction"] == "Sell" else "Buy"
        units, amount, nav = ev["units"], ev["amount"], ev["nav"]
        if not units and amount:
            nav = nav or price_on(con, asset, "Mutual Funds", ev["date"], sym)
            units = round(amount / nav, 3) if nav else None
        if not units:
            mark(ev, "review", note="no units and no NAV to derive them", asset=asset)
            continue
        w0, w1 = (D(ev["date"]) - dt.timedelta(days=5)).isoformat(), (D(ev["date"]) + dt.timedelta(days=5)).isoformat()
        cands = [dict(r) for r in con.execute(
            "SELECT * FROM trades WHERE asset=? AND date BETWEEN ? AND ? AND type IN (?, 'SIP', 'Buy') ORDER BY ABS(julianday(date)-julianday(?))",
            (asset, w0, w1, typ, ev["date"])) if r["id"] not in used and ((r["type"] == "Sell") == (typ == "Sell"))]
        hit = next((t for t in cands if abs(t["units"] - units) <= max(0.002, 0.005 * units)), None) or \
            next((t for t in cands if amount and abs(t["amount"] - amount) <= max(2, 0.01 * amount)), None)
        if hit:
            if abs(hit["units"] - units) > max(0.002, 0.005 * units) and ev["units"]:      # email has exact units: wins
                con.execute("UPDATE trades SET units=?, price=?, source=source||'+gmail' WHERE id=?",
                            (units, hit["amount"] / units if units else hit["price"], hit["id"]))
                mark(ev, "adjusted", [hit["id"]], f"units {hit['units']:g} -> {units:g} ({ev['platform']})", asset)
            else:
                mark(ev, "matched", [hit["id"]], asset=asset)
            continue
        add_trade({**ev, "platform": ev["platform"]}, asset, "Mutual Funds", "SIP" if ev["direction"] == "SIP" else typ,
                  units, nav or (amount / units), amount or units * (nav or 0), f"gmail:{(ev['platform'] or 'mf').lower().replace(' ', '')}",
                  "missing in sheet")
    con.commit()
    return stats
