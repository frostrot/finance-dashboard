"""Documents for v3: the same intake and PDF recognition as sources/inbox.py + sources/statements.py, but every
recognised document becomes a v3 `document` row (parsed payload) instead of v2 ledger writes.

Until v2 is deleted, the v2 statement parsers are reused by intercepting their storage calls (store / reconcile_bank /
set_state) for the duration of one call; at the v2 removal step those functions return their parsed rows directly."""
import contextlib
import datetime as dt
import json
import re
import shutil

from . import documents
from .authority import save as save_trades
from .market import SymbolMap, resolve_mf


@contextlib.contextmanager
def _capture_v2_storage():
    """Collect what sources/statements.py would have written (records, bank rows, state values)."""
    from ..sources import statements
    got = {"recs": [], "bank": None, "state": {}}
    saved = statements.store, statements.reconcile_bank, statements.set_state

    def store(con, rec, source=None, source_ref=None, mailbox=None):
        got["recs"].append(rec)
        return "txns"

    def reconcile_bank(con, acct, rows, lo, hi, fname):
        got["bank"] = (acct, rows, lo, hi)
        return {"rows": len(rows)}

    def set_state(con, k, v):
        got["state"][k] = json.loads(v)
    statements.store, statements.reconcile_bank, statements.set_state = store, reconcile_bank, set_state
    try:
        yield got
    finally:
        statements.store, statements.reconcile_bank, statements.set_state = saved


def statement(con, text, meta, fname):
    """Route a non-CAS PDF by content into a v3 document. Returns a result dict or None if unknown."""
    from ..core import parsers
    from ..sources import epf_passbook, statements
    sub, snd = meta.get("subject", ""), meta.get("sender", "")
    m = {"received": meta.get("received"), "sender": snd, "subject": sub}
    if epf_passbook.is_passbook(text):
        p = epf_passbook.parse(text, fname)
        dates = [r["date"] for r in p["rows"]] or [b["date"] for b in p["balances"]]
        documents.save(con, "epf_passbook", fname, p, min(dates) if dates else None, max(dates) if dates else None, meta=m, file_name=fname)
        return {"epf_rows": len(p["rows"])}
    if statements.SUMMARY.search(sub) or statements.SUMMARY.search(text[:3000]):
        return {"skipped": "relationship summary"}
    if "Trades executed" in sub or statements.NSE_ROW.search(text):
        return nse_trades(con, text, meta, fname)
    if re.search(r"current value of investment in your Public Provident Fund", text) or \
            (re.search(r"PRAN|Pension Management", text) and "Total Units" in text):
        with _capture_v2_storage() as got:
            res = statements.ppf(con, text) if "Public Provident Fund" in text else statements.nps(con, text)
        for k, v in got["state"].items():
            documents.save(con, k, f"{fname}:{k}", v, v["date"], v["date"], meta=m, file_name=fname)
        return res
    bank = parsers.detect_bank(snd, sub, text[:1500])
    received = dt.datetime.fromisoformat(meta["received"]) if meta.get("received") else dt.datetime.now()
    if re.search(r"credit card", sub + text[:3000], re.I):
        with _capture_v2_storage() as got:
            statements.card_statement(con, bank or "Card", text, fname)
        recs = got["recs"]
        acct = recs[0]["account"] if recs else f"{bank or 'Card'} CC xx{statements._card_last4(text, fname)}"
        rows = [{"date": r["ts"][:10], "desc": r.get("core") or r.get("merchant") or "", "amount": r["amount"],
                 "credit": r["direction"] == "credit", "merchant": r.get("merchant")} for r in recs]
        summary = (parsers.card_statement(bank or "Card", sub, text, received) or [{}]) if hasattr(parsers, "card_statement") else [{}]
        terms = parsers.statement_terms(text, received) if hasattr(parsers, "statement_terms") else {}
        dates = [r["date"] for r in rows] or [received.date().isoformat()]
        documents.save(con, "card_statement", fname, {"account": acct, "rows": rows, "terms": terms,
                                                       "total_due": (summary[0] or {}).get("amount")},
                       min(dates), terms.get("statement_date") or max(dates), account=acct, meta=m, file_name=fname)
        return {"card_rows": len(rows)}
    if re.search(r"opening balance|statement of account|statement for (?:the )?period|tran(?:saction)? date|closing balance", sub + text[:4000], re.I):
        with _capture_v2_storage() as got:
            res = statements.account_statement(con, bank or "Bank", text, fname)
        if got["bank"]:
            acct, rows, lo, hi = got["bank"]
            documents.save(con, "bank_statement", fname, {"account": acct, "rows": rows}, lo, hi, account=acct, meta=m, file_name=fname)
            return res
        return closing_balance(con, bank or "Bank", text, fname, m)
    return None


def closing_balance(con, bank, text, fname, meta):
    mm = re.findall(r"Total ([\d,.]+) ([\d,.]+) ([\d,.]+)", text)
    p = re.search(r"Statement from (\d\d-\d\d-\d{4}) To (\d\d-\d\d-\d{4})", text)
    cid = re.search(r"Customer ID: ?\w*?(\d{4})\b", text)
    if not (mm and p):
        return None
    end = dt.datetime.strptime(p.group(2), "%d-%m-%Y").isoformat()
    acct = f"{bank} Bank xx{cid.group(1) if cid else '????'}"
    bal = float(mm[-1][2].replace(",", "").rstrip("."))
    documents.save(con, "bank_balance", fname, {"account": acct, "ts": end, "balance": bal}, end[:10], end[:10], account=acct, meta=meta, file_name=fname)
    return {"balance_as_of": end[:10]}


def nse_trades(con, text, meta, fname):
    from collections import defaultdict
    from ..core.parsers import broker_name
    from ..core.config import load_config
    from ..sources.statements import NSE_ROW
    rec = dt.datetime.fromisoformat(meta["received"]) if meta.get("received") else dt.datetime.now()
    m = re.search(r"for (\d{1,2}-[A-Z]{3}-\d{4})", meta.get("body", "") or "")
    day = (dt.datetime.strptime(m.group(1), "%d-%b-%Y").date() if m else rec.date()).isoformat()
    alias = SymbolMap(con).alias
    broker = broker_name(text[:3000], meta.get("body", "") or "") or load_config().get("default_platform", {}).get("Stocks")
    groups = defaultdict(lambda: [0, 0.0])
    for r in NSE_ROW.finditer(text):
        g = groups[(alias.get(r.group("sym"), r.group("sym")), "sell" if r.group("side") == "S" else "buy")]
        g[0] += int(r.group("qty"))
        g[1] += float(r.group("val"))
    rows = [{"asset": s, "cls": "Stocks", "date": day, "side": side, "units": q, "price": v / q, "amount": v} for (s, side), (q, v) in groups.items()]
    save_trades(con, fname, "exchange", rows, day, day, platform=broker, file_name=fname)
    return {"trades": len(rows), "date": day}


def cas(con, d, fname):
    """casparser output -> cas_mf trade document (registrar) or cas_demat holdings document (depository)."""
    from ..core.parsers import broker_name
    from ..sources.inbox import TYPE_MAP, _iso
    from . import entities as E
    if "folios" in d:
        rows, assets, holdings = [], [], []
        for folio in d["folios"]:
            for sch in folio["schemes"]:
                iid = resolve_mf(con, sch["scheme"], sch.get("amfi"), isin=sch.get("isin"))
                asset = E.instrument_row(con, iid)["name"]
                assets.append(asset)
                stamp = {}
                for t in sch["transactions"]:
                    if "STAMP" in str(t["type"]).upper():
                        stamp[str(t["date"])] = stamp.get(str(t["date"]), 0) + abs(float(t["amount"] or 0))
                for t in sch["transactions"]:
                    typ = TYPE_MAP.get(str(t["type"]).split(".")[-1])
                    if not typ or not t.get("units"):
                        continue
                    units = abs(float(t["units"]))
                    rows.append({"asset": asset, "cls": "Mutual Funds", "date": str(t["date"]), "side": "sell" if typ == "Sell" else "buy",
                                 "units": units, "price": float(t["nav"] or 0) or abs(float(t["amount"] or 0)) / units,
                                 "amount": (abs(float(t["amount"] or 0)) + (stamp.pop(str(t["date"]), 0) if typ != "Sell" else 0)) or None})
                holdings.append({"asset": asset, "isin": sch.get("isin"), "units": float(sch["close"]), "source": "CAMS/KFin"})
        period = d["statement_period"]
        lo, hi = _iso(period.get("from") or period.get("from_")), _iso(period["to"])
        save_trades(con, fname, "cas_mf", rows, lo, hi, assets, file_name=fname)
        documents.save(con, "cas_demat", f"{fname}:holdings", {"scope": "registrar", "as_of": hi, "rows": holdings}, hi, hi, file_name=fname)
        return {"mf_txns": len(rows)}
    if "accounts" in d:
        smap, rows = SymbolMap(con), []
        asof = _iso(d["statement_period"]["to"])
        for acc in d["accounts"]:
            broker = broker_name(acc.get("name") or "")
            for e in acc["equities"]:
                name = smap.resolve(e["isin"], e.get("name") or "") if e["isin"].startswith("INE") else None
                rows.append({"asset": name or e.get("symbol") or e.get("name") or e["isin"], "isin": e["isin"], "name": e.get("name") or "",
                             "units": float(e["num_shares"]), "source": f"{d['file_type']} {acc['name']}", "broker": broker})
            for mf in acc["mutual_funds"]:
                iid = resolve_mf(con, mf.get("name") or mf["isin"], mf.get("amfi"), isin=mf.get("isin"))
                rows.append({"asset": E.instrument_row(con, iid)["name"], "isin": mf.get("isin"), "units": float(mf["balance"]),
                             "source": f"{d['file_type']} demat", "broker": broker})
        documents.save(con, "cas_demat", fname, {"scope": "depository", "as_of": asof, "rows": rows}, asof, asof, file_name=fname)
        return {"holdings": len(rows)}
    return None


def rta_statement(con, text, fname):
    """Single-AMC account statement: redemption lines matched to the holding with exactly that many units."""
    held = {r["instrument"]: r["units"] for r in con.execute("SELECT instrument, SUM(units) units FROM v_holdings GROUP BY instrument")}
    rows = []
    for m in re.finditer(r"Gross Redemption\(NAV Dt\.(\d\d/\d\d/\d{4})\) \S+ ([\d.]+) ([\d,]+\.\d+) [\d.]+ ([\d,]+\.\d+) [\d,.]+", text):
        d = dt.datetime.strptime(m.group(1), "%d/%m/%Y").date().isoformat()
        nav, gross, units = float(m.group(2)), float(m.group(3).replace(",", "")), float(m.group(4).replace(",", ""))
        net = re.search(r"Net Redemption\(NAV Dt\." + re.escape(m.group(1)) + r"\) \S+ ([\d,]+\.\d+)", text)
        asset = next((a for a, u in held.items() if abs(u - units) < 0.002), None)
        rows.append({"date": d, "asset": asset or f"unmatched redemption of {units} units", "platform": "KFintech statement",
                     "direction": "Sell", "units": units, "amount": float(net.group(1).replace(",", "")) if net else gross, "nav": nav})
    if rows:
        documents.save(con, "rta_statement", fname, {"rows": rows}, min(r["date"] for r in rows), max(r["date"] for r in rows), file_name=fname)
    return len(rows)


def tradebook_csv(con, path):
    from ..core.parsers import MF_PLATFORM
    from ..sources.tradebook import BROKER, load_csv
    rows = load_csv(path)
    if not rows:
        return None
    smap = None
    out = []
    for r in rows:
        mf = r.get("segment") == "MF"
        if mf:
            from . import entities as E
            name = E.instrument_row(con, resolve_mf(con, r["symbol"].title(), plan="Direct" if "DIRECT" in r["symbol"].upper() else "Regular",
                                                    isin=r["isin"] or None))["name"]
        else:
            smap = smap or SymbolMap(con)
            name = smap.resolve(r["isin"], r["symbol"]) or r["symbol"]
        out.append({"asset": name, "cls": "Mutual Funds" if mf else "Stocks", "date": r["date"], "side": r["side"], "units": r["units"],
                    "price": r["price"], "trade_id": r.get("trade_id"), "platform": MF_PLATFORM.get(BROKER, BROKER) if mf else BROKER})
    save_trades(con, path.name, "tradebook", out, file_name=path.name)
    return {"rows": len(out)}


def run(con):
    """Same flow as sources/inbox.run: watch-folder intake, tradebook CSVs, then PDFs (CAS first, then statements)."""
    import logging
    import pdfplumber
    from ..sources import inbox as v2, intake
    from .pipeline import transaction
    for p in (v2.INBOX, v2.DONE, v2.FAILED):
        p.mkdir(parents=True, exist_ok=True)
    stats = {"downloads": intake.collect(con)}
    for f in sorted(v2.INBOX.glob("*.csv")):
        if intake.classify(f, []) == "tradebook":
            with transaction(con):
                stats[f.name] = tradebook_csv(con, f)
            shutil.move(str(f), v2.DONE / f.name)
    pws = v2._passwords()
    if pws:
        for f in v2.FAILED.glob("*.pdf"):
            shutil.move(str(f), v2.INBOX / f.name)
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    for f in sorted(v2.INBOX.glob("*.pdf")):
        import casparser
        data = None
        for pw in pws or [""]:
            try:
                data = casparser.read_cas_pdf(str(f), pw)
                break
            except Exception:
                continue
        res = None
        with transaction(con):
            if data is not None:
                res = cas(con, data if isinstance(data, dict) else data.model_dump(), f.name)
            else:
                meta_f = f.with_name(f.name + ".meta.json")
                meta = json.loads(meta_f.read_text()) if meta_f.exists() else {}
                text = None
                for pw in pws or [""]:
                    try:
                        with pdfplumber.open(str(f), password=pw) as p:
                            text = "\n".join((pg.extract_text() or "") for pg in p.pages)
                        break
                    except Exception:
                        continue
                if text:
                    try:
                        res = statement(con, text, meta, f.name)
                    except Exception as e:
                        res = {"error": str(e)[:200]}
                    if res is None and re.search(r"Account Statement|FOLIO NUMBER", text):
                        res = {"rta_rows": rta_statement(con, text, f.name)}
        dest = v2.DONE if res is not None else v2.FAILED
        shutil.move(str(f), dest / f.name)
        stats[f.name] = res if res is not None else "failed"
    for mf in v2.INBOX.glob("*.meta.json"):
        pdf = mf.name[:-len(".meta.json")]
        if not (v2.INBOX / pdf).exists():
            shutil.move(str(mf), (v2.DONE if (v2.DONE / pdf).exists() else v2.FAILED) / mf.name)
    return stats
