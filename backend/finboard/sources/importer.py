"""One-time import of an existing trade log spreadsheet (.xlsx), stored as a `seed_sheet` document (resolve turns its
rows into trades; statements and CAS override them for the periods they cover).

Expected columns (first sheet row is a header): Date, Asset Class, Asset Name, Type, Units, Price, Total Amount.
Type is one of Buy | Sell | SIP | Bonus | Split | Interest. Sheet name and file path come from config.json "importer"."""
import datetime as dt
import warnings
from pathlib import Path

import openpyxl

from ..core.config import ROOT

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


def rows(path):
    """Spreadsheet -> [{row, date, asset_class, asset, type, units, price, amount}]."""
    warnings.filterwarnings("ignore")
    wb = openpyxl.load_workbook(path, data_only=True)
    sheet = _imp().get("sheet", "Trade_SIP_Log")
    ws = wb[sheet] if sheet in wb.sheetnames else wb.worksheets[0]
    out = []
    for rownum, r in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        date, cls, name, typ, units, price, amount = r[:7]
        if not date or not name:
            continue
        if isinstance(date, dt.datetime):
            date = date.date()
        cls, name = canonical(cls, name)
        units, amount = float(units or 0), float(amount or 0)
        price = float(price) if isinstance(price, (int, float)) else (amount / units if units else 0)
        out.append({"row": rownum, "date": date.isoformat(), "asset_class": cls, "asset": name, "type": typ, "units": units,
                    "price": price, "amount": amount})
    return out


def run(con, path=None):
    """Store the spreadsheet as one seed_sheet document (re-importing the same file replaces it)."""
    from ..store import documents
    from ..store.pipeline import transaction
    path = Path(path) if path else default_path()
    rs = rows(path)
    if not rs:
        return "no rows"
    with transaction(con):
        documents.save(con, "seed_sheet", f"seed:{path.name}", {"rows": rs, "origin": path.name},
                       min(r["date"] for r in rs), max(r["date"] for r in rs), file_name=path.name)
    return f"seed: {len(rs)} rows from {path.name}"
