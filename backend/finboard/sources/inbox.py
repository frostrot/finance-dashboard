"""CAS / statement PDFs: auto-saved from Gmail (CAMS, KFintech, NSDL, CDSL) or dropped into data/inbox by hand.

CAMS/KFin detailed CAS -> MF transactions newer than the seed history are imported, and closing units are reconciled.
NSDL/CDSL CAS          -> demat holdings (stocks + MFs) are reconciled against the ledger; mismatches are surfaced.
"""
import datetime as dt
import hashlib
import json
import re
import shutil

from ..core.parsers import broker_name
from ..core.db import ROOT, set_state
from .gmail import secret
from ..core import authority
from ..core.ingest import resolve_mf

INBOX = ROOT / "data" / "inbox"
DONE = ROOT / "data" / "processed"
FAILED = ROOT / "data" / "failed"
TYPE_MAP = {"PURCHASE": "Buy", "PURCHASE_SIP": "SIP", "SWITCH_IN": "Buy", "SWITCH_IN_MERGER": "Buy",
            "REDEMPTION": "Sell", "SWITCH_OUT": "Sell", "SWITCH_OUT_MERGER": "Sell", "DIVIDEND_REINVEST": "Buy"}


def save_pdf(fn, data, sender="", subject="", received=None, body=""):
    INBOX.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha1(data).hexdigest()[:10]
    if any((d / f"{h}_{re.sub(r'[^A-Za-z0-9._-]', '_', fn)}").exists() for d in (DONE, FAILED)):
        return                                                     # already handled
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", fn)
    (INBOX / f"{h}_{safe}").write_bytes(data)
    (INBOX / f"{h}_{safe}.meta.json").write_text(json.dumps({"sender": sender, "subject": subject,
                                                            "received": received.isoformat() if received else None, "body": body}))


# Built-in password templates covering the rules Indian banks, RTAs, depositories and brokers print in their emails.
# Fields: {PAN} {pan} {N4} {n4} {Nn4} (first 4 letters of name: UPPER/lower/Capitalised) {DDMM} {DDMMYYYY} {YYYY}
# {PRAN}, and {ID} = every identifier you stored (customer IDs, CIFs, CRNs, client IDs...). Add your own in
# config.json "document_password_templates", referencing a specific identifier as {id:<name>}.
DEFAULT_TEMPLATES = [
    "{PAN}", "{pan}", "{PRAN}",
    "{N4}{DDMM}", "{n4}{DDMM}", "{Nn4}{DDMM}", "{DDMM}", "{DDMMYYYY}",
    "{N4}{DDMMYYYY}", "{n4}{DDMMYYYY}", "{N4}{YYYY}", "{n4}{YYYY}", "{DDMM}{YY}",
    "{PAN}{DDMMYYYY}", "{pan}{DDMMYYYY}", "{PAN}{DDMM}",
    "{N4}{ID}", "{n4}{ID}", "{ID}", "{ID}{DDMM}", "{N4}{ID4}", "{n4}{ID4}",
]
CORE_FIELDS = {"pan", "name", "dob", "pran", "cas"}


def keychain_accounts():
    """Account names stored under the finboard-cas service (names only; secrets are never read here)."""
    import subprocess
    out = subprocess.run(["/usr/bin/security", "dump-keychain"], capture_output=True, text=True).stdout
    names, cur = set(), {}
    for line in out.splitlines():
        m = re.search(r'"(svce|acct)"<blob>="([^"]*)"', line)
        if m:
            cur[m.group(1)] = m.group(2)
            if "svce" in cur and "acct" in cur:
                if cur["svce"] in ("finboard-cas", "finance-dashboard-cas"):
                    names.add(cur["acct"])
                cur = {}
        elif line.startswith("keychain:") or line.startswith("class:"):
            cur = {}
    return names


def _passwords():
    """Candidate passwords for statement PDFs: built-in templates + config templates, filled from Keychain values.
    Works for any bank: store an identifier under any name (e.g. `id:hdfc_customer`) and it is tried automatically."""
    from ..core.config import load_config
    get = lambda a: secret("finboard-cas", a)
    pan, name, dob, pran, cas = (get(k) for k in ("pan", "name", "dob", "pran", "cas"))
    ids = {}
    for acct in keychain_accounts() - CORE_FIELDS:
        v = get(acct)
        if v:
            ids[acct.removeprefix("id:")] = v
    n4 = re.sub(r"[^A-Za-z]", "", name or "")[:4]
    base = {"PAN": pan, "pan": pan.lower() if pan else None, "PRAN": pran,
            "N4": n4.upper() or None, "n4": n4.lower() or None, "Nn4": n4.capitalize() or None,
            "DDMM": dob[:4] if dob else None, "DDMMYYYY": dob, "YYYY": dob[4:] if dob else None, "YY": dob[6:] if dob else None}
    templates = DEFAULT_TEMPLATES + list(load_config().get("document_password_templates", []))
    out = [cas] if cas else []
    for t in templates:
        fields = re.findall(r"\{([^}]+)\}", t)
        id_values = list(ids.values()) if any(f in ("ID", "ID4") for f in fields) else [None]
        for idv in id_values:
            vals = dict(base, ID=idv, ID4=idv[-4:] if idv else None, **{f"id:{k}": v for k, v in ids.items()})
            if all(vals.get(f) for f in fields):
                out.append(re.sub(r"\{([^}]+)\}", lambda m: vals[m.group(1)], t))
    seen = set()
    return [p for p in out if p and not (p in seen or seen.add(p))]

def run(con):
    import casparser
    INBOX.mkdir(parents=True, exist_ok=True)
    DONE.mkdir(parents=True, exist_ok=True)
    FAILED.mkdir(parents=True, exist_ok=True)
    from . import intake, tradebook
    stats_tb = {"downloads": intake.collect(con)}                     # content-recognised files from watch folders
    for f in sorted(INBOX.glob("*.csv")):
        if intake.classify(f, []) == "tradebook":
            stats_tb[f.name] = tradebook.ingest_file(con, f)
    pws = _passwords()
    if pws:                                   # a password was added since: retry everything that failed before
        for f in FAILED.glob("*.pdf"):
            shutil.move(str(f), INBOX / f.name)
    pdfs = sorted(INBOX.glob("*.pdf"))
    if not pdfs:
        return stats_tb if len(stats_tb) > 1 or stats_tb["downloads"] else "no new files"
    stats = {"files": 0, "mf_txns": 0, "reconciled": 0, "failed": 0}
    recon = []
    for f in pdfs:
        data = None
        for pw in pws or [""]:
            try:
                data = casparser.read_cas_pdf(str(f), pw)
                break
            except Exception:
                continue
        if data is None:
            res = other_statement(con, f, pws)
            if res is not None:
                shutil.move(str(f), DONE / f.name)
                stats["statements"] = stats.get("statements", 0) + 1
                for k, v in res.items():
                    if isinstance(v, (int, float)) and k not in ("balance", "ppf_value"):
                        stats[k] = stats.get(k, 0) + v
                continue
            n = rta_statement_fallback(con, f, pws)
            if n is None:
                shutil.move(str(f), FAILED / f.name)
                stats["failed"] += 1
            else:
                shutil.move(str(f), DONE / f.name)
                stats["rta_soa_rows"] = stats.get("rta_soa_rows", 0) + n
            continue
        stats["files"] += 1
        d = data if isinstance(data, dict) else data.model_dump()
        if "folios" in d:                                   # CAMS / KFintech: the MF registrar of record, any broker or app
            rows, assets = [], []
            for folio in d["folios"]:
                for sch in folio["schemes"]:
                    asset = resolve_mf(con, sch["scheme"], sch.get("amfi"))
                    assets.append(asset)
                    stamp = {}
                    for t in sch["transactions"]:
                        if "STAMP" in str(t["type"]).upper():
                            stamp[str(t["date"])] = stamp.get(str(t["date"]), 0) + abs(float(t["amount"] or 0))
                    for t in sch["transactions"]:
                        typ = TYPE_MAP.get(str(t["type"]).split(".")[-1])
                        if not typ or not t.get("units"):
                            continue                         # stamp duty, tax and other rows without units
                        units = abs(float(t["units"]))
                        rows.append({"asset": asset, "cls": "Mutual Funds", "date": str(t["date"]),
                                     "side": "sell" if typ == "Sell" else "buy", "units": units,
                                     "price": float(t["nav"] or 0) or abs(float(t["amount"] or 0)) / units,
                                     "amount": (abs(float(t["amount"] or 0)) + (stamp.pop(str(t["date"]), 0) if typ != "Sell" else 0)) or None})
                    recon.append({"asset": asset, "source_units": float(sch["close"]), "source": "CAMS/KFin", "asof": d["statement_period"]["to"]})
            period = d["statement_period"]
            authority.save(con, f.name, "cas_mf", rows, _iso(period.get("from") or period.get("from_")), _iso(period["to"]), assets)
            stats["mf_txns"] += len(rows)
        elif "accounts" in d:                               # NSDL / CDSL
            for acc in d["accounts"]:
                for e in acc["equities"]:
                    recon.append({"asset": e.get("symbol") or e.get("name") or e["isin"], "isin": e["isin"], "name": e.get("name") or "",
                                  "source_units": float(e["num_shares"]), "source": f"{d['file_type']} {acc['name']}",
                                  "asof": d["statement_period"]["to"], "broker": broker_name(acc.get("name") or "")})
                for m in acc["mutual_funds"]:
                    recon.append({"asset": resolve_mf(con, m.get("name") or m["isin"], m.get("amfi")),
                                  "source_units": float(m["balance"]), "source": f"{d['file_type']} demat", "asof": d["statement_period"]["to"],
                                  "broker": broker_name(acc.get("name") or "")})
        shutil.move(str(f), DONE / f.name)
    for m in INBOX.glob("*.meta.json"):                     # metadata follows its PDF
        pdf = m.name[:-len(".meta.json")]
        if not (INBOX / pdf).exists():
            dest = DONE if (DONE / pdf).exists() else FAILED
            shutil.move(str(m), dest / m.name)
    con.commit()
    if recon:
        reconcile_holdings(con, recon)
        stats["reconciled"] = len(recon)
    return stats


def rta_statement_fallback(con, f, pws):
    """KFintech/CAMS single-AMC account statements (not a CAS). Redemption lines are matched to the holding
    with exactly that many units, which is unambiguous. Returns rows added, or None if the file isn't one."""
    import pdfplumber
    text = None
    for pw in pws or [""]:
        try:
            with pdfplumber.open(str(f), password=pw) as p:
                text = "\n".join((pg.extract_text() or "") for pg in p.pages)
            break
        except Exception:
            continue
    if not text or not re.search(r"Account Statement|FOLIO NUMBER", text):
        return None
    from ..analytics.legacy_v2.portfolio import load_trades, replay
    lots = replay(load_trades(con))[0]
    held = {a: sum(l.units for l in ls) for a, ls in lots.items()}
    n = 0
    for m in re.finditer(r"Gross Redemption\(NAV Dt\.(\d\d/\d\d/\d{4})\) \S+ ([\d.]+) ([\d,]+\.\d+) [\d.]+ ([\d,]+\.\d+) [\d,.]+", text):
        d = dt.datetime.strptime(m.group(1), "%d/%m/%Y").date().isoformat()
        nav, gross, units = float(m.group(2)), float(m.group(3).replace(",", "")), float(m.group(4).replace(",", ""))
        net = re.search(r"Net Redemption\(NAV Dt\." + re.escape(m.group(1)) + r"\) \S+ ([\d,]+\.\d+)", text)
        amount = float(net.group(1).replace(",", "")) if net else gross
        asset = next((a for a, u in held.items() if abs(u - units) < 0.002), None)
        r = con.execute("INSERT OR IGNORE INTO evidence(kind,date,asset_hint,platform,direction,units,amount,nav,mailbox,source_ref)"
                        " VALUES('mf',?,?,?,?,?,?,?,?,?)",
                        (d, asset or f"unmatched redemption of {units} units", "KFintech statement", "Sell", units, amount, nav, "statement", f.name))
        n += r.rowcount
    con.commit()
    return n


def other_statement(con, f, pws):
    import logging
    import pdfplumber
    from .statements import handle
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    meta_f = f.with_name(f.name + ".meta.json")
    meta = json.loads(meta_f.read_text()) if meta_f.exists() else {}
    for pw in pws or [""]:
        try:
            with pdfplumber.open(str(f), password=pw) as p:
                text = "\n".join((pg.extract_text() or "") for pg in p.pages)
            break
        except Exception:
            text = None
    if not text or "Account Statement" in text[:400] and "FOLIO" in text[:400]:
        return None
    try:
        return handle(con, text, meta, f.name)
    except Exception as e:
        return {"error": str(e)[:200]}


def _iso(d):
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return dt.datetime.strptime(str(d), fmt).date().isoformat()
        except ValueError:
            continue
    return str(d)


def reconcile_holdings(con, recon):
    """Statement units vs ledger units *as of the statement date*; equities resolved by ISIN, SGBs by series name."""
    from ..analytics.legacy_v2.portfolio import load_trades, replay
    from ..core.reconcile import SymbolMap
    smap = SymbolMap(con)
    trades = load_trades(con)
    sgbs = {re.sub(r"[^0-9A-Z]", "", a.upper()): a for a in {t["asset"] for t in trades if t["asset_class"] == "Gold"}}
    prev = json.loads((con.execute("SELECT v FROM state WHERE k='reconciliation'").fetchone() or {"v": '{"rows": []}'})["v"])
    rows = {(_iso(r["asof"]), r["asset"]): r for r in prev.get("rows", []) if "ledger_units" in r and len(r.get("asof", "")) == 10}
    cache = {}
    for r in recon:
        r["asof"] = _iso(r["asof"])
        if r.get("isin", "").startswith("INE"):
            r["asset"] = smap.resolve(r["isin"], r.get("name") or r["asset"]) or r["asset"]
        elif "SGB" in (r.get("name") or r["asset"]).upper():
            m = re.search(r"SGB (\d{4}-\d{2}) SERIES ([IVX]+)", (r.get("name") or r["asset"]).upper())
            key = re.sub(r"[^0-9A-Z]", "", f"SGB {m.group(1)} SERIES {m.group(2)}") if m else ""
            r["asset"] = sgbs.get(key, r["asset"])
        if r["asof"] not in cache:
            cache[r["asof"]] = replay([t for t in trades if t["date"] <= r["asof"]])[0]
        r["ledger_units"] = sum(l.units for l in cache[r["asof"]].get(r["asset"], []))
        r["ok"] = abs(r["ledger_units"] - r["source_units"]) < 0.01
        if not r["ok"]:      # settlement lag: purchases in the last 3 days may be allotted after the statement date
            early = (dt.date.fromisoformat(r["asof"]) - dt.timedelta(days=3)).isoformat()
            if early not in cache:
                cache[early] = replay([t for t in trades if t["date"] <= early])[0]
            if abs(sum(l.units for l in cache[early].get(r["asset"], [])) - r["source_units"]) < 0.01:
                r["ok"], r["note"] = True, "matches once in-flight allotment settles"
        rows[(r["asof"], r["asset"])] = r
    out = sorted(rows.values(), key=lambda r: (r["asof"], r["asset"]))
    # Two kinds of statement, each complete only for its own scope:
    #   depository (CDSL/NSDL): every demat holding (stocks, ETFs, SGBs, demat MFs)  -> may declare a stock absent
    #   registrar (CAMS/KFin):  every non-demat MF folio                               -> checks MF units only
    scope = lambda r: "registrar" if r["source"].startswith(("CAMS", "KFin")) else "depository"
    latest_of = {}
    for r in out:
        latest_of[scope(r)] = max(latest_of.get(scope(r), ""), r["asof"])
    current = [r for r in out if r["asof"] == latest_of[scope(r)]]
    latest = latest_of.get("depository")
    if not latest:                                   # no depository statement yet: nothing can be declared absent
        set_state(con, "reconciliation", json.dumps({"checked": dt.datetime.now().isoformat(timespec="seconds"),
                                                     "latest": max(latest_of.values()), "rows": current}, default=str))
        con.commit()
        return
    # stocks the ledger holds in a broker demat that the depository no longer shows
    zerodha = {r["asset"] for r in out if r.get("broker")}
    broker_of = {r["asset"]: r["broker"] for r in out if r.get("broker")}
    in_latest = {r["asset"] for r in out if r["asof"] == latest and scope(r) == "depository"}
    held = cache.get(latest) or replay([t for t in trades if t["date"] <= latest])[0]
    cls = {t["asset"]: t["asset_class"] for t in trades}
    for a, ls in held.items():
        u = sum(l.units for l in ls)
        if u > 1e-6 and cls.get(a) == "Stocks" and a not in in_latest and (a in zerodha or not any(t["asset"] == a and t["date"] > latest for t in trades)):
            out.append({"asset": a, "asof": latest, "source": "Depository (absent)", "source_units": 0.0, "ledger_units": u, "ok": False})
    # email-as-truth for stocks: the depository is complete for this PAN, so correct the ledger to it
    from ..core.reconcile import price_on
    for r in [r for r in out if r["asof"] == latest and scope(r) == "depository" and not r["ok"] and cls.get(r["asset"]) == "Stocks"]:
        diff = r["ledger_units"] - r["source_units"]
        if abs(diff) < 1e-6 or con.execute("SELECT 1 FROM trades WHERE asset=? AND source='cas-adjust' AND date=?", (r["asset"], latest)).fetchone():
            continue
        px = price_on(con, r["asset"], "Stocks", latest) or 0
        con.execute("INSERT INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (latest, "Stocks", r["asset"], "Sell" if diff > 0 else "Buy", abs(diff), px, abs(diff) * px, broker_of.get(r["asset"]) or "Demat", "cas-adjust",
                     f"CDSL CAS {latest}: depository {r['source_units']:g} vs ledger {r['ledger_units']:g}; exit/entry date unknown, priced at statement-date close",
                     "statement"))
        r["ok"], r["note"] = True, "ledger corrected to depository"
    set_state(con, "reconciliation", json.dumps({"checked": dt.datetime.now().isoformat(timespec="seconds"),
                                                 "latest": latest, "rows": [r for r in out if r["asof"] == latest_of[scope(r)]],
                                                 "history_mismatches": sum(1 for r in out if not r["ok"])}))
