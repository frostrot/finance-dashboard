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


BROKER = "Zerodha"            # this CSV layout is Zerodha Console's tradebook export


def rows_to_doc(con, rows):
    from ..core.parsers import MF_PLATFORM
    out = []
    for r in rows:
        mf = r.get("segment") == "MF"
        a, cls = resolve(con, r["isin"], r["symbol"], "MF" if mf else "EQ")
        out.append({"asset": a, "cls": cls, "date": r["date"], "side": r["side"], "units": r["units"], "price": r["price"],
                    "trade_id": r.get("trade_id"), "platform": MF_PLATFORM.get(BROKER, BROKER) if mf else BROKER})
    return out


def ingest_file(con, path):
    """Store the tradebook as an authoritative document; pipeline.resolve() applies it."""
    from ..core import authority
    rows = load_csv(path)
    if not rows:
        return None
    doc = rows_to_doc(con, rows)
    authority.save(con, Path(path).name, "tradebook", doc)
    shutil.move(str(path), DONE / Path(path).name)
    return {"rows": len(doc), "from": min(r["date"] for r in doc), "to": max(r["date"] for r in doc)}
