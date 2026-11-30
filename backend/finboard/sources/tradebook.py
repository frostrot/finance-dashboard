"""Broker tradebooks (Zerodha Coin/Kite CSV exports): the most authoritative source for trades.

Source precedence for the same transaction:
    tradebook / CAS  >  allotment email  >  fund-house SMS  >  inferred from bank debit  >  imported sheet
Within a tradebook's date range and for the instruments it contains, ledger trades are matched one-to-one:
matched rows take the tradebook's exact units/price/date; tradebook rows missing from the ledger are added; ledger rows
the tradebook doesn't contain are removed. Rows are stored, so this is re-applied after every sync (idempotent).
"""
import csv
import datetime as dt
import json
import re
import shutil
from pathlib import Path

from ..core.db import ROOT

INBOX = ROOT / "data" / "inbox"
DONE = ROOT / "data" / "processed"
WATCH = [Path.home() / "Downloads"]
PATTERNS = ("tradebook-*.csv",)


def collect_downloads(con):
    """Copy new tradebook exports from ~/Downloads into the inbox (originals are left alone)."""
    seen = set(json.loads((con.execute("SELECT v FROM state WHERE k='downloads_seen'").fetchone() or {"v": "[]"})["v"]))
    n = 0
    for d in WATCH:
        for pat in PATTERNS:
            for f in d.glob(pat):
                key = f"{f.name}:{int(f.stat().st_mtime)}:{f.stat().st_size}"
                if key not in seen:
                    shutil.copy2(f, INBOX / f.name)
                    seen.add(key)
                    n += 1
    con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('downloads_seen',?)", (json.dumps(sorted(seen)),))
    return n


# ---------------------------------------------------------------- ISIN -> asset
def isin_map(con):
    cache = json.loads((con.execute("SELECT v FROM state WHERE k='isin_map'").fetchone() or {"v": "{}"})["v"])
    from .prices import S
    changed = False
    for r in con.execute("SELECT asset, symbol FROM assets WHERE provider='mfapi' AND symbol<>''").fetchall():
        if r["asset"] in cache.values():
            continue
        try:
            meta = S.get(f"https://api.mfapi.in/mf/{r['symbol']}/latest", timeout=20).json()["meta"]
            for k in ("isin_growth", "isin_div_reinvestment"):
                if meta.get(k):
                    cache[meta[k]] = r["asset"]
                    changed = True
        except Exception:
            continue
    if changed:
        con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('isin_map',?)", (json.dumps(cache),))
    return cache


def resolve(con, isin, name, cls):
    if cls == "MF":
        m = isin_map(con)
        if isin in m:
            return m[isin], "Mutual Funds"
        from ..core.ingest import resolve_mf
        a = resolve_mf(con, name.title(), plan="Direct" if "DIRECT" in name.upper() else "Regular")
        cache = isin_map(con)
        cache[isin] = a
        con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('isin_map',?)", (json.dumps(cache),))
        return a, "Mutual Funds"
    from ..core.reconcile import SymbolMap
    sym = SymbolMap(con).resolve(isin, name) or name
    return sym, "Stocks"


# ---------------------------------------------------------------- parse + apply
def load_csv(path):
    rows = []
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            if not r.get("trade_date") or not r.get("quantity"):
                continue
            rows.append({"symbol": r["symbol"].strip(), "isin": (r.get("isin") or "").strip(), "date": r["trade_date"][:10],
                         "side": r["trade_type"].strip().lower(), "units": float(r["quantity"]), "price": float(r["price"]),
                         "segment": (r.get("segment") or "").upper(), "trade_id": r.get("trade_id") or r.get("order_id")})
    return rows


def ingest_file(con, path):
    rows = load_csv(path)
    if not rows:
        return None
    stats = apply(con, rows, Path(path).name)                    # resolves each row's asset
    con.execute("INSERT OR REPLACE INTO state(k,v) VALUES(?,?)", (f"tradebook:{Path(path).name}", json.dumps(rows)))
    con.commit()
    shutil.move(str(path), DONE / Path(path).name)
    return stats


def apply(con, rows, fname):
    lo, hi = min(r["date"] for r in rows), max(r["date"] for r in rows)
    stats = {"rows": len(rows), "confirmed": 0, "corrected": 0, "added": 0, "removed": 0}
    by_asset = {}
    for r in rows:
        a, cls = resolve(con, r["isin"], r["symbol"], "MF" if r["segment"] == "MF" else "EQ")
        r["asset"], r["cls"] = a, cls
        by_asset.setdefault(a, []).append(r)
    for asset, trs in by_asset.items():
        cls = trs[0]["cls"]
        led = [dict(x) for x in con.execute(
            """SELECT id, date, type, units, price, amount, source FROM trades WHERE asset=? AND type IN ('Buy','SIP','Sell')
               AND date BETWEEN date(?, '-4 day') AND date(?, '+4 day')""", (asset, lo, hi))]
        used = set()
        for i, r in enumerate(sorted(trs, key=lambda x: x["date"])):
            amt = round(r["units"] * r["price"], 2)
            want_sell = r["side"] == "sell"
            best = None
            for t in led:
                if t["id"] in used or (t["type"] == "Sell") != want_sell:
                    continue
                gap = abs((dt.date.fromisoformat(t["date"]) - dt.date.fromisoformat(r["date"])).days)
                if gap > 4:
                    continue
                close = abs(t["amount"] - amt) <= max(0.02 * amt, 5) or abs(t["units"] - r["units"]) <= 0.01 * r["units"]
                score = gap + (0 if close else 10)
                if best is None or score < best[0]:
                    best = (score, t)
            ref = f"{fname}#{r['trade_id'] or i}"
            if best and best[0] < 10:
                t = best[1]
                used.add(t["id"])
                exact = abs(t["units"] - r["units"]) < 0.0005 and t["date"] == r["date"]
                con.execute("""UPDATE trades SET units=?, price=?, amount=?, date=?, platform='Zerodha Coin',
                               source=CASE WHEN source LIKE '%+tradebook' THEN source ELSE source||'+tradebook' END WHERE id=?""",
                            (r["units"], r["price"], amt, r["date"], t["id"]))
                stats["confirmed" if exact else "corrected"] += 1
            else:
                cur = con.execute("INSERT OR IGNORE INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox)"
                                  " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                  (r["date"], cls, asset, "Sell" if want_sell else "Buy", r["units"], r["price"], amt,
                                   "Zerodha Coin", "tradebook", ref, "tradebook"))
                if cur.rowcount:
                    used.add(cur.lastrowid)
                    stats["added"] += 1
                else:   # already inserted on a previous apply
                    x = con.execute("SELECT id FROM trades WHERE source='tradebook' AND source_ref=?", (ref,)).fetchone()
                    if x:
                        used.add(x["id"])
                    stats["confirmed"] += 1
        # anything else recorded for this fund inside the tradebook's window that the broker never executed
        gone = [t["id"] for t in led if t["id"] not in used and lo <= t["date"] <= hi]
        con.executemany("DELETE FROM trades WHERE id=?", [(x,) for x in gone])
        stats["removed"] += len(gone)
    con.execute("INSERT OR REPLACE INTO state(k,v) VALUES(?,?)", (f"tradebook_stats:{fname}", json.dumps({"from": lo, "to": hi, **stats})))
    con.commit()
    return stats


def reapply_all(con):
    out = {}
    for k, v in con.execute("SELECT k, v FROM state WHERE k LIKE 'tradebook:%'").fetchall():
        out[k.split(":", 1)[1]] = apply(con, json.loads(v), k.split(":", 1)[1])
    return out


def covered(con):
    """(asset, from, to) windows that a tradebook makes authoritative."""
    out = []
    for k, v in con.execute("SELECT k, v FROM state WHERE k LIKE 'tradebook:%'").fetchall():
        rows = json.loads(v)
        lo, hi = min(r["date"] for r in rows), max(r["date"] for r in rows)
        for a in {r.get("asset") for r in rows if r.get("asset")}:
            out.append((a, lo, hi))
    return out
