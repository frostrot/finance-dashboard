"""Broker tradebooks (Zerodha Coin/Kite CSV exports): parsed here, stored as a `tradebook` document by
finboard/store/inbox.py, applied by store/authority.py.
"""
import csv
import datetime as dt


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
