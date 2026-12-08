"""Documents: intake from watch folders, then every recognised PDF/CSV (CAS, statements, passbooks, tradebooks,
exchange trade confirmations) becomes a `document` row with its parsed payload (store/documents.py). Recognition and
parsing are sources/statements.py, sources/epf_passbook.py and sources/tradebook.py; this module only routes and stores.
"""
import datetime as dt
import json
import re
import shutil

from . import documents
from .authority import save as save_trades
from .market import SymbolMap, resolve_mf


def statement(con, text, meta, fname):
    """Route a non-CAS PDF by content into a document. Returns a result dict or None if unknown."""
    from ..core import parsers
    from ..sources import epf_passbook, statements
    sub, snd = meta.get("subject", ""), meta.get("sender", "")
    m = {"received": meta.get("received"), "sender": snd, "subject": sub}
    if epf_passbook.is_passbook(text):
        p = epf_passbook.parse(text, fname)
        dates = [r["date"] for r in p["rows"]] or [b["date"] for b in p["balances"]]
        documents.save(con, "epf_passbook", fname, p, min(dates) if dates else None, max(dates) if dates else None, meta=m, file_name=fname)
        return {"epf_rows": len(p["rows"])}
    sb = statements.summary_balances(parsers.detect_bank(snd, sub, text[:1500]) or "Bank", text)
    for b in sb:                     # a statement (or relationship summary) that states each account's closing balance
        documents.save(con, "bank_balance", f"{fname}:{b['account']}", b, b["ts"][:10], b["ts"][:10], account=b["account"], meta=m,
                       file_name=fname)
    if sb:
        return {"balances": {b["account"]: b["balance"] for b in sb}}
    if statements.SUMMARY.search(sub) or statements.SUMMARY.search(text[:3000]):
        return {"skipped": "relationship summary"}
    if statements.NOT_NEEDED.search(sub) or statements.NOT_NEEDED.search(text[:3000]):
        return {"skipped": "no ledger data (margin/retention/weekly broker statement or receipt)"}
    us = statements.us_trade_confirmation(text)
    if us is not None:
        return us_trades(con, us, meta, fname)
    dp = statements.dp_holdings(text)
    if dp is not None:
        return dp_statement(con, dp, meta, fname)
    if "Trades executed" in sub or statements.NSE_ROW.search(text):
        return nse_trades(con, text, meta, fname)
    # nps/ppf/bank statements carry their own identity (PRAN, account number); trade documents need the owner
    if re.search(r"current value of investment in your Public Provident Fund", text):
        v = statements.ppf(text)
        if v:
            documents.save(con, "ppf_statement", f"{fname}:ppf_statement", v, v["date"], v["date"], meta=m, file_name=fname)
        return v
    if re.search(r"PRAN|Pension Management", text) and "Total Units" in text:
        v = statements.nps(text)
        if v:
            documents.save(con, "nps_statement", f"{fname}:nps_statement", v, v["date"], v["date"], meta=m, file_name=fname)
        return v
    bank = parsers.detect_bank(snd, sub, text[:1500])
    received = dt.datetime.fromisoformat(meta["received"]) if meta.get("received") else dt.datetime.now()
    if re.search(r"credit card", sub + text[:3000], re.I):
        recs = statements.card_statement(bank or "Card", text, fname)
        acct = recs[0]["account"] if recs else f"{bank or 'Card'} CC xx{statements._card_last4(text, fname)}"
        rows = [{"date": r["ts"][:10], "desc": r.get("core") or r.get("merchant") or "", "amount": r["amount"],
                 "credit": r["direction"] == "credit", "merchant": r.get("merchant")} for r in recs]
        summary = parsers.card_statement(bank or "Card", sub, text, received) or [{}]
        terms = parsers.statement_terms(text, received)
        dates = [r["date"] for r in rows] or [received.date().isoformat()]
        documents.save(con, "card_statement", fname, {"account": acct, "rows": rows, "terms": terms,
                                                       "total_due": (summary[0] or {}).get("amount")},
                       min(dates), terms.get("statement_date") or max(dates), account=acct, meta=m, file_name=fname)
        return {"card_rows": len(rows)}
    if re.search(r"opening balance|statement of account|statement for (?:the )?period|tran(?:saction)? date|closing balance", sub + text[:4000], re.I):
        st = statements.account_statement(bank or "Bank", text, fname)
        if st:
            documents.save(con, "bank_statement", fname, {"account": st["account"], "rows": st["rows"]}, st["date_from"], st["date_to"],
                           account=st["account"], meta=m, file_name=fname)
            return {"bank_rows": len(st["rows"])}
        pb = statements.portfolio_balances(bank or "Bank", text)
        for b in pb:
            documents.save(con, "bank_balance", f"{fname}:{b['account']}", b, b["ts"][:10], b["ts"][:10], account=b["account"], meta=m,
                           file_name=fname)
        if pb:
            return {"balances": {b["account"]: b["balance"] for b in pb}}
        cb = statements.closing_balance(bank or "Bank", text)
        if cb:
            documents.save(con, "bank_balance", fname, cb, cb["ts"][:10], cb["ts"][:10], account=cb["account"], meta=m, file_name=fname)
            return {"balance_as_of": cb["ts"][:10]}
    return None


def dp_statement(con, dp, meta, fname):
    """A depository participant's holding statement: the person's demat holdings on one date (like a depository CAS)."""
    from ..core.parsers import broker_name
    from . import entities as E
    inv = doc_investor(meta, stated_email=dp["email"])
    broker = broker_name(" ".join((meta or {}).get(k) or "" for k in ("sender", "subject")))
    smap, rows = SymbolMap(con), []
    for r in dp["rows"]:
        if r["isin"].startswith("INF"):
            name = E.instrument_row(con, resolve_mf(con, r["name"], None, isin=r["isin"]))["name"]
        else:
            name = smap.resolve(r["isin"], r["name"]) or r["name"]
        rows.append({"asset": name, "isin": r["isin"], "name": r["name"], "units": r["units"], "source": "DP holding statement",
                     "broker": broker})
    documents.save(con, "cas_demat", fname, {"scope": "depository", "as_of": dp["as_of"], "rows": rows, **({"investor": inv} if inv else {})},
                   dp["as_of"], dp["as_of"], file_name=fname)
    return {"holdings": len(rows)}


def us_trades(con, fills, meta, fname):
    """A US broker's trade confirmation: fills summed per (symbol, day, side), cost including commission, in rupees at
    that day's exchange rate. An exchange-kind document: it confirms or adds, never removes."""
    from collections import defaultdict
    from ..core.parsers import broker_name
    from .store import fx_rate
    broker = broker_name(*((meta or {}).get(k) or "" for k in ("sender", "subject", "body")))
    groups = defaultdict(lambda: [0.0, 0.0, None])
    for f in fills:
        g = groups[(f["symbol"], f["date"], f["side"])]
        g[0] += f["units"]
        g[1] += f["amount"]
        g[2] = f["currency"]
    rows = []
    for (sym, day, side), (units, amt, cur) in groups.items():
        inr = round(amt * (fx_rate(con, cur, day) or 0), 2)
        rows.append({"asset": sym, "cls": "US Stocks", "date": day, "side": side, "units": round(units, 9), "price": inr / units,
                     "amount": inr, "currency_amount": round(amt, 2), "currency": cur})
    if not rows:
        return {"trades": 0}
    days = sorted(r["date"] for r in rows)
    save_trades(con, fname, "exchange", rows, days[0], days[-1], platform=broker, file_name=fname, investor=doc_investor(meta))
    return {"trades": len(rows), "date": days[-1]}


def nse_trades(con, text, meta, fname):
    from collections import defaultdict
    from ..core.parsers import broker_name
    from ..sources.statements import NSE_ROW
    rec = dt.datetime.fromisoformat(meta["received"]) if meta.get("received") else dt.datetime.now()
    m = re.search(r"for (\d{1,2}-[A-Z]{3}-\d{4})", meta.get("body", "") or "")
    day = (dt.datetime.strptime(m.group(1), "%d-%b-%Y").date() if m else rec.date()).isoformat()
    alias = SymbolMap(con).alias
    broker = broker_name(text[:3000], meta.get("body", "") or "")             # None when the document doesn't say
    groups = defaultdict(lambda: [0, 0.0])
    for r in NSE_ROW.finditer(text):
        g = groups[(alias.get(r.group("sym"), r.group("sym")), "sell" if r.group("side") == "S" else "buy")]
        g[0] += int(r.group("qty"))
        g[1] += float(r.group("val"))
    rows = [{"asset": s, "cls": "Stocks", "date": day, "side": side, "units": q, "price": v / q, "amount": v} for (s, side), (q, v) in groups.items()]
    save_trades(con, fname, "exchange", rows, day, day, platform=broker, file_name=fname, investor=doc_investor(meta, text[:5000]))
    return {"trades": len(rows), "date": day}


def doc_investor(meta, text="", stated_email=None):
    """Whose document (None = the user): the investor whose registered email the document states, else the owner of the
    mailbox it arrived in (config gmail.accounts[].investor). A statement in the user's own name and email stays theirs
    even if it was forwarded to another mailbox."""
    from ..core import investors
    from ..core.config import load_config
    if stated_email:
        own = {(load_config().get("gmail") or {}).get("user", "").lower()} | \
              {(b.get("user") or "").lower() for b in (load_config().get("gmail") or {}).get("accounts") or [] if not b.get("investor")}
        if stated_email.strip().lower() in own - {""}:
            return None
        inv = investors.of_email(stated_email)
        if inv:
            return inv
    return investors.from_text(text) or investors.of_mailbox((meta or {}).get("mailbox"))


def cas(con, d, fname, meta=None):
    """casparser output -> cas_mf trade document (registrar) or cas_demat holdings document (depository)."""
    inv = doc_investor(meta, stated_email=(d.get("investor_info") or {}).get("email"))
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
        save_trades(con, fname, "cas_mf", rows, lo, hi, assets, file_name=fname, investor=inv)
        documents.save(con, "cas_demat", f"{fname}:holdings", {"scope": "registrar", "as_of": hi, "rows": holdings, **({"investor": inv} if inv else {})},
                       hi, hi, file_name=fname)
        return {"mf_txns": len(rows)}
    if "accounts" in d:
        smap, rows = SymbolMap(con), []
        asof = _iso(d["statement_period"]["to"])
        for acc in d["accounts"]:
            dp = " ".join(str(acc.get(k) or "") for k in ("name", "dp_name", "broker", "dp_id")).strip()
            broker = broker_name(dp)
            for e in acc["equities"]:
                name = smap.resolve(e["isin"], e.get("name") or "") if e["isin"].startswith("INE") else None
                rows.append({"asset": name or e.get("symbol") or e.get("name") or e["isin"], "isin": e["isin"], "name": e.get("name") or "",
                             "units": float(e["num_shares"]), "source": f"{d['file_type']} {acc.get('name') or dp}", "broker": broker})
            for mf in acc["mutual_funds"]:
                iid = resolve_mf(con, mf.get("name") or mf["isin"], mf.get("amfi"), isin=mf.get("isin"))
                rows.append({"asset": E.instrument_row(con, iid)["name"], "isin": mf.get("isin"), "units": float(mf["balance"]),
                             "source": f"{d['file_type']} {acc.get('name') or dp}", "broker": broker})
        documents.save(con, "cas_demat", fname, {"scope": "depository", "as_of": asof, "rows": rows, **({"investor": inv} if inv else {})},
                       asof, asof, file_name=fname)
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
    """Watch-folder intake, tradebook CSVs, then PDFs (CAS first, then statements, then single-AMC statements)."""
    import logging
    import pdfplumber
    from ..sources import inbox as src, intake
    from .pipeline import transaction
    for p in (src.INBOX, src.DONE, src.FAILED):
        p.mkdir(parents=True, exist_ok=True)
    stats = {"downloads": intake.collect(con)}
    for f in sorted(src.INBOX.glob("*.csv")):
        if intake.classify(f, []) == "tradebook":
            with transaction(con):
                stats[f.name] = tradebook_csv(con, f)
            shutil.move(str(f), src.DONE / f.name)
    pws = src._passwords()
    if pws:
        for f in src.FAILED.glob("*.pdf"):
            shutil.move(str(f), src.INBOX / f.name)
            meta = f.with_name(f.name + ".meta.json")          # the mail's subject/sender travel with the file
            if meta.exists():
                shutil.move(str(meta), src.INBOX / meta.name)
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    for f in sorted(src.INBOX.glob("*.pdf")):
        import casparser
        data = None
        for pw in pws or [""]:
            try:
                data = casparser.read_cas_pdf(str(f), pw)
                break
            except Exception:
                continue
        res = None
        meta_f = f.with_name(f.name + ".meta.json")
        meta = json.loads(meta_f.read_text()) if meta_f.exists() else {}
        with transaction(con):
            if data is not None:
                res = cas(con, data if isinstance(data, dict) else data.model_dump(), f.name, meta)
            else:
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
        dest = src.DONE if res is not None else src.FAILED
        shutil.move(str(f), dest / f.name)
        stats[f.name] = res if res is not None else "failed"
    for mf in src.INBOX.glob("*.meta.json"):
        pdf = mf.name[:-len(".meta.json")]
        if not (src.INBOX / pdf).exists():
            shutil.move(str(mf), (src.DONE if (src.DONE / pdf).exists() else src.FAILED) / mf.name)
    return stats
