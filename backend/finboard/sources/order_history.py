"""Order-history spreadsheets (.xlsx) that brokers and MF apps export: one row per executed order, found by its header
row, not by who made the file. Two layouts are recognised:

  funds   "Scheme Name | Transaction Type | Units | NAV | Amount | Date"
  stocks  "Stock name | Symbol | ISIN | Type | Quantity | Value | Exchange | Exchange Order Id | Execution date and time |
           Order status"   (only Executed orders count)

store/inbox.py saves the result as a `tradebook` document (exact for its instruments inside its period). The text of
the cells above the header (name, PAN) is returned too, so the document can be attributed to the right investor."""
import datetime as dt
import re

FUND_HEAD = ("scheme name", "transaction type", "units", "nav", "amount", "date")
STOCK_HEAD = ("stock name", "symbol", "isin", "type", "quantity", "value")
CLIENT_CODE = re.compile(r"(?:Unique )?Client (?:Code|ID)\s*:?\s*([A-Z0-9]{5,})", re.I)
PERIOD = re.compile(r"(?:FROM|from)\s+(\w{3} \d\d \d{4}|\d\d-\d\d-\d{4})\s+(?:TO|to)\s+(\w{3} \d\d \d{4}|\d\d-\d\d-\d{4})")


def _num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return float(str(v).replace(",", "").strip())


def _date(v):
    if isinstance(v, (dt.date, dt.datetime)):
        return (v.date() if isinstance(v, dt.datetime) else v).isoformat()
    s = str(v).strip()
    for fmt in ("%d %b %Y", "%d-%m-%Y %I:%M %p", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y", "%b %d %Y"):
        try:
            return dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def load_xlsx(path):
    """-> {"kind": "funds"|"stocks", "rows": [...], "text": header text, "period": (from, to) or None} or None."""
    import openpyxl
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    lines = [[c for c in r] for r in wb.active.iter_rows(values_only=True)]
    head_i, kind = None, None
    for i, r in enumerate(lines):
        cells = tuple(str(c).strip().lower() for c in r if c is not None)
        if cells[:len(FUND_HEAD)] == FUND_HEAD:
            head_i, kind = i, "funds"
            break
        if cells[:len(STOCK_HEAD)] == STOCK_HEAD:
            head_i, kind = i, "stocks"
            break
    if head_i is None:
        return None
    text = "\n".join(" ".join(str(c) for c in r if c is not None) for r in lines[:head_i])
    code = CLIENT_CODE.search(text)
    p = PERIOD.search(text)
    period = (_date(p.group(1)), _date(p.group(2))) if p else None
    head = [str(c).strip().lower() if c is not None else "" for c in lines[head_i]]
    col = {h: j for j, h in enumerate(head) if h}
    rows = []
    for r in lines[head_i + 1:]:
        if not any(c is not None for c in r):
            continue
        g = lambda k: r[col[k]] if k in col and col[k] < len(r) else None      # noqa: E731
        if kind == "funds":
            units, nav, amount, day = _num(g("units")), _num(g("nav")), _num(g("amount")), _date(g("date"))
            typ = str(g("transaction type") or "").lower()
            if not (units and day):
                continue
            side = "sell" if re.search(r"redeem|redemption|sell|switch.?out", typ) else "buy"
            rows.append({"asset": str(g("scheme name")).strip(), "cls": "Mutual Funds", "date": day, "side": side, "units": units,
                         "price": nav or (amount / units if amount else 0), "amount": amount})
        else:
            status = str(g("order status") or "executed").lower()
            qty, value = _num(g("quantity")), _num(g("value"))
            day = _date(g("execution date and time"))
            if "execut" not in status or not (qty and day):
                continue
            rows.append({"asset": str(g("symbol") or g("stock name")).strip(), "isin": str(g("isin") or "").strip(), "cls": "Stocks",
                         "date": day, "side": "sell" if str(g("type")).strip().lower() == "sell" else "buy", "units": qty,
                         "price": value / qty if value else 0, "amount": value, "trade_id": str(g("exchange order id") or "") or None})
    return {"kind": kind, "rows": rows, "text": text, "period": period, "client_code": code.group(1) if code else None}
