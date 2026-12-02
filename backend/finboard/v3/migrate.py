"""Build a v3 database from a v2 one: carry over sources and non-derivable rows, then rebuild everything derived.

    python -m finboard.v3 migrate <old_v2.db> <new_v3.db> [--seed path.xlsx]

Never writes to the old file (opened read-only). What is carried over, and why:
  raw_messages                      -> raw_message (immutable capture; timestamps normalised to 19 chars)
  trade_documents                   -> document (exchange / tradebook / cas_mf)
  state bank_rows:*                 -> document bank_statement (the parsed statement lines)
  txns source='statement'           -> document card_statement per PDF (v2 kept no copy of the parsed PDF: lines it had
                                       merged into an alert were deleted, so only the surviving lines exist)
  epf_passbook + epf passbook rows  -> document epf_passbook per file
  state nps_statement/ppf_statement -> document nps_statement / ppf_statement
  state reconciliation              -> document cas_demat (depository / registrar holdings by statement date)
  evidence from RTA statements      -> document rta_statement
  account_balances statement/manual -> document bank_balance / manual_entry
  seed sheet                        -> document seed_sheet (from the .xlsx when available, else the v2 seed rows)
  assets, prices, fx, snapshots     -> instrument (+ aliases), price, fx, snapshot
  state cursors, runs               -> state, runs
Everything else (txns, trades, evidence status, nach, epf, unparsed, missed, mandates, valuations) is re-derived by
replaying raw_message and the documents through today's parsers (pipeline.rebuild).
"""
import datetime as dt
import json
import sqlite3
from collections import defaultdict
from pathlib import Path

from . import documents, entities as E
from .pipeline import connect, rebuild, transaction
from .store import norm_ts

KEEP_STATE = ("gmail_", "sms_", "organize_", "downloads_seen", "intake", "raw_backfilled", "sms_raw_backfilled")


def _old(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _has(con, t):
    return con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone() is not None


def _state(old, k):
    r = old.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
    return json.loads(r[0]) if r else None


def seed_rows_xlsx(path):
    """Rows of a trade-log spreadsheet, the same way sources/importer.py reads them."""
    import warnings
    import openpyxl
    from ..sources.importer import _imp, canonical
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


def migrate(old_path, new_path, seed_path=None, log=print):
    old = _old(old_path)
    if Path(new_path).exists():
        raise SystemExit(f"{new_path} exists: migrate builds a NEW file")
    new = connect(new_path)
    stats = {}
    with transaction(new):
        # ---- instruments, prices, fx
        for a in old.execute("SELECT * FROM assets ORDER BY rowid"):
            amfi = a["symbol"] if a["provider"] == "mfapi" and (a["symbol"] or "").isdigit() else None
            E.instrument(new, a["asset"], a["asset_class"], a["provider"], a["symbol"] if a["symbol"] is not None else "",
                         amfi=amfi, currency=a["currency"])
        for isin, name in (_state(old, "isin_map") or {}).items():
            iid = E.find_instrument(new, name)
            if iid:
                if not new.execute("SELECT 1 FROM instrument WHERE isin=?", (isin,)).fetchone():
                    new.execute("UPDATE instrument SET isin=? WHERE id=? AND (isin IS NULL OR isin='')", (isin, iid))
                new.execute("INSERT OR IGNORE INTO instrument_alias(alias, instrument_id, kind) VALUES(?,?,'isin')", (isin, iid))
        ids = {}
        for (asset,) in old.execute("SELECT DISTINCT asset FROM prices"):
            ids[asset] = E.find_instrument(new, asset) or E.instrument(new, asset, "Stocks")
        new.executemany("INSERT OR REPLACE INTO price(instrument_id, date, price) VALUES(?,?,?)",
                        ((ids[r[0]], r[1], r[2]) for r in old.execute("SELECT asset, date, price FROM prices")))
        new.executemany("INSERT OR REPLACE INTO fx VALUES(?,?,?)", old.execute("SELECT pair, date, rate FROM fx"))
        new.executemany("INSERT OR REPLACE INTO snapshot(date, json) VALUES(?,?)", old.execute("SELECT date, json FROM snapshots"))
        new.executemany("INSERT INTO runs(job, started, finished, ok, detail) VALUES(?,?,?,?,?)",
                        old.execute("SELECT job, started, finished, ok, detail FROM runs ORDER BY id DESC LIMIT 500").fetchall()[::-1])
        for r in old.execute("SELECT k, v FROM state"):
            if r["k"].startswith(KEEP_STATE):
                new.execute("INSERT OR REPLACE INTO state(k, v) VALUES(?,?)", (r["k"], r["v"]))
        # ---- raw messages
        n = 0
        for r in old.execute("SELECT * FROM raw_messages ORDER BY received, ref"):
            new.execute("""INSERT OR IGNORE INTO raw_message(ref, channel, mailbox, received, sender, subject, body, captured)
                           VALUES(?,?,?,?,?,?,?,?)""", (r["ref"], r["channel"], r["mailbox"], norm_ts(r["received"]), r["sender"],
                                                       r["subject"], r["body"], r["captured"]))
            n += 1
        stats["raw_messages"] = n
        # ---- trade documents
        for d in old.execute("SELECT * FROM trade_documents ORDER BY added, doc_id"):
            documents.save(new, d["kind"], d["doc_id"], {"rows": json.loads(d["rows"]), "assets": json.loads(d["assets"] or "[]")},
                           d["date_from"], d["date_to"], platform=d["platform"], file_name=d["doc_id"])
        stats["trade_documents"] = old.execute("SELECT COUNT(*) FROM trade_documents").fetchone()[0]
        # ---- bank statements
        nb = 0
        for r in old.execute("SELECT k, v FROM state WHERE k LIKE 'bank_rows:%' ORDER BY k"):
            _, acct, fname = r["k"].split(":", 2)
            j = json.loads(r["v"])
            documents.save(new, "bank_statement", fname, {"account": acct, "rows": j["rows"]}, j["lo"], j["hi"], account=acct, file_name=fname)
            nb += 1
        stats["bank_statements"] = nb
        # ---- card statements (surviving lines only)
        groups = defaultdict(list)
        for t in old.execute("SELECT * FROM txns WHERE source='statement' ORDER BY id"):
            fname = (t["source_ref"] or "statement").split(":", 1)[0]
            groups[(fname, t["account"])].append({"date": t["ts"][:10], "desc": t["raw"] or t["merchant"] or "", "amount": t["amount"],
                                                  "credit": t["direction"] == "credit", "merchant": t["merchant"]})
        for (fname, acct), rows in groups.items():
            documents.save(new, "card_statement", f"{fname}|{acct}", {"account": acct, "rows": rows, "partial": True,
                                                                       "note": "migrated from v2: lines v2 had merged into alerts are not available"},
                           min(r["date"] for r in rows), max(r["date"] for r in rows), account=acct, file_name=fname)
        stats["card_statements"] = len(groups)
        # ---- EPF passbooks
        if _has(old, "epf_passbook"):
            files = defaultdict(list)
            for r in old.execute("SELECT * FROM epf_passbook ORDER BY rowid"):
                files[r["source"]].append({k: r[k] for k in r.keys() if k != "source"})
            for fname, rows in files.items():
                bal = [{"member": b["member"], "date": b["date"], "balance": b["balance"], "kind": b["month"].split("-", 1)[1]}
                       for b in old.execute("SELECT * FROM epf WHERE source_ref LIKE ?", (f"passbook:{fname}:%",))]
                documents.save(new, "epf_passbook", fname, {"member": rows[0]["member"], "rows": rows, "balances": bal},
                               min(r["date"] for r in rows), max(r["date"] for r in rows), file_name=fname)
            stats["epf_passbooks"] = len(files)
        # ---- NPS / PPF statements
        for k, kind in (("nps_statement", "nps_statement"), ("ppf_statement", "ppf_statement")):
            j = _state(old, k)
            if j:
                documents.save(new, kind, f"v2:{k}:{j['date']}", j, j["date"], j["date"])
        # ---- depository / registrar holdings
        rec = _state(old, "reconciliation") or {}
        snaps = defaultdict(list)
        for r in rec.get("rows", []):
            if r.get("source", "").startswith("Depository (absent)"):
                continue
            scope = "registrar" if r.get("source", "").startswith(("CAMS", "KFin")) else "depository"
            snaps[(scope, r["asof"][:10])].append({"asset": r["asset"], "isin": r.get("isin"), "name": r.get("name"),
                                                    "units": r["source_units"], "source": r.get("source"), "broker": r.get("broker")})
        for (scope, asof), rows in snaps.items():
            documents.save(new, "cas_demat", f"v2:holdings:{scope}:{asof}", {"scope": scope, "as_of": asof, "rows": rows}, asof, asof)
        stats["holding_snapshots"] = len(snaps)
        # ---- RTA statements (evidence parsed from PDFs)
        rta = defaultdict(list)
        for e in old.execute("SELECT * FROM evidence WHERE mailbox='statement' ORDER BY id"):
            rta[e["source_ref"]].append({"date": e["date"], "asset": e["asset_hint"], "platform": e["platform"], "direction": e["direction"],
                                         "units": e["units"], "amount": e["amount"], "nav": e["nav"]})
        for fname, rows in rta.items():
            documents.save(new, "rta_statement", fname, {"rows": rows}, min(r["date"] for r in rows), max(r["date"] for r in rows), file_name=fname)
        stats["rta_statements"] = len(rta)
        # ---- balances only a statement PDF or a human gave
        for b in old.execute("SELECT * FROM account_balances WHERE source IN ('statement','manual') ORDER BY ts"):
            if b["source"] == "manual":
                new.execute("INSERT INTO manual_entry(kind, account_id, as_of, amount_p, note, added) VALUES('balance',?,?,?,?,?)",
                            (E.account(new, b["account"]), norm_ts(b["ts"]), E.P(b["balance"]), "migrated from v2",
                             dt.datetime.now().isoformat(timespec="seconds")))
            else:
                documents.save(new, "bank_balance", f"v2:balance:{b['account']}:{b['ts']}", {"account": b["account"], "ts": b["ts"],
                               "balance": b["balance"]}, b["ts"][:10], b["ts"][:10], account=b["account"])
        # ---- seed sheet
        rows, origin = None, None
        if seed_path and Path(seed_path).exists():
            rows, origin = seed_rows_xlsx(seed_path), Path(seed_path).name
        else:
            rows = [{"row": (t["source_ref"] or "").rsplit("#r", 1)[-1], "date": t["date"], "asset_class": t["asset_class"], "asset": t["asset"],
                     "type": t["type"], "units": t["units"], "price": t["price"], "amount": t["amount"], "platform": t["platform"]}
                    for t in old.execute("SELECT * FROM trades WHERE source LIKE 'seed_xlsx%' ORDER BY id")]
            origin = "v2 seed rows (as corrected by later documents)"
        if rows:
            documents.save(new, "seed_sheet", f"seed:{origin}", {"rows": rows, "origin": origin},
                           min(r["date"] for r in rows), max(r["date"] for r in rows), file_name=origin)
        stats["seed_rows"] = len(rows or [])
    stats["rebuild"] = rebuild(new)
    log(json.dumps({k: v for k, v in stats.items() if k != "rebuild"}))
    return new, stats
