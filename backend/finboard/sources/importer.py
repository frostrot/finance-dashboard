"""One-time import of an existing trade log spreadsheet (.xlsx) into the ledger.

Expected columns (first sheet row is a header): Date, Asset Class, Asset Name, Type, Units, Price, Total Amount.
Type is one of Buy | Sell | SIP | Bonus | Split | Interest. Sheet name and file path come from config.json "importer"."""
import datetime as dt
import warnings
from pathlib import Path

import openpyxl

from ..core.db import ROOT, connect

def default_path():
    return ROOT / _imp().get("file", "data/seed/trades.xlsx")

# Normalise names used in the sheet to canonical asset ids.
RENAME = {
    "CURRENCY:BTCINR": "BTC",
    "CURRENCY:ETHINR": "ETH",
    "CURRENCY:USDTINR": "USDT",
    "NSE:MCX": "MCX",
}
def _imp():
    from ..core.config import load_config
    return load_config().get("importer", {})


def canonical(asset_class, name):
    cfg = _imp()
    name = {**RENAME, **cfg.get("rename", {})}.get(name, name)
    if asset_class == "Stocks" and name in set(cfg.get("us_stocks", [])):
        asset_class = "US Stocks"
    if asset_class == "Stocks" and name in set(cfg.get("unlisted", [])):
        asset_class = "Unlisted"
    return asset_class, name


def run(path=None):
    path = Path(path) if path else default_path()
    warnings.filterwarnings("ignore")
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[_imp().get("sheet", "Trade_SIP_Log")] if _imp().get("sheet", "Trade_SIP_Log") in wb.sheetnames else wb.worksheets[0]
    con = connect()
    n = 0
    for rownum, r in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        date, cls, name, typ, units, price, amount = r[:7]
        if not date or not name:
            continue
        if isinstance(date, dt.datetime):
            date = date.date()
        cls, name = canonical(cls, name)
        units = float(units or 0)
        amount = float(amount or 0)
        price = float(price) if isinstance(price, (int, float)) else (amount / units if units else 0)
        cur = con.execute(
            "INSERT OR IGNORE INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (date.isoformat(), cls, name, typ, units, price, amount, None, "seed_xlsx", f"{path.name}#r{rownum}"),
        )
        n += cur.rowcount
    con.commit()
    print(f"seed: inserted {n} trades")
    return n
