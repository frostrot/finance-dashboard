"""Old (v2) vs new (store) on independent totals. Reports counts and percentages only (never raw personal values), so
its output can be pasted into docs.

    python -m finboard.store compare <old_v2.db> [<new_v3.db>]
"""
import sqlite3
from collections import defaultdict


def _old(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _pct(a, b):
    if not a and not b:
        return 0.0
    return round(100.0 * (b - a) / (abs(a) or 1), 3)


def _acct_map(new):
    """v2 account label -> v3 account id (through account_alias)."""
    return {r[0]: r[1] for r in new.execute("SELECT alias, account_id FROM account_alias")}


def _inst_map(new):
    return {r[0]: r[1] for r in new.execute("SELECT alias, instrument_id FROM instrument_alias")}


def compare(old_path, new):
    old = _old(old_path)
    out = {}
    amap, imap = _acct_map(new), _inst_map(new)

    # ---- cash: count and sum per (account, month, direction)
    o = defaultdict(lambda: [0, 0])
    for r in old.execute("SELECT account, substr(ts,1,7) m, direction, COUNT(*) n, SUM(CAST(ROUND(amount*100) AS INT)) s FROM txns GROUP BY 1,2,3"):
        k = (amap.get(r["account"]), r["m"], r["direction"])
        o[k][0] += r["n"]
        o[k][1] += r["s"]
    n = defaultdict(lambda: [0, 0])
    for r in new.execute("SELECT account_id, month, direction, COUNT(*) n, SUM(amount_p) s FROM v_ledger GROUP BY 1,2,3"):
        n[(r["account_id"], r["month"], r["direction"])] = [r["n"], r["s"]]
    keys = set(o) | set(n)
    same = sum(1 for k in keys if o.get(k, [0, 0]) == n.get(k, [0, 0]))
    out["cash_cells(account,month,direction)"] = {"cells": len(keys), "identical": same, "identical_pct": round(100 * same / max(1, len(keys)), 1)}
    out["cash_rows"] = {"old": sum(v[0] for v in o.values()), "new": sum(v[0] for v in n.values()),
                        "diff_pct": _pct(sum(v[0] for v in o.values()), sum(v[0] for v in n.values()))}
    for d in ("debit", "credit"):
        a = sum(v[1] for k, v in o.items() if k[2] == d)
        b = sum(v[1] for k, v in n.items() if k[2] == d)
        out[f"cash_sum_{d}"] = {"diff_pct": _pct(a, b)}
    per_acct = {}
    for aid, name in new.execute("SELECT id, type FROM account WHERE type IN ('bank','card','wallet')"):
        a = sum(v[0] for k, v in o.items() if k[0] == aid)
        b = sum(v[0] for k, v in n.items() if k[0] == aid)
        if a or b:
            per_acct[f"{name}#{aid}"] = {"rows_diff_pct": _pct(a, b),
                                         "debit_sum_diff_pct": _pct(sum(v[1] for k, v in o.items() if k[0] == aid and k[2] == "debit"),
                                                                    sum(v[1] for k, v in n.items() if k[0] == aid and k[2] == "debit"))}
    out["cash_by_account"] = per_acct
    # ---- cash by kind (what income / spend totals would show)
    ok = {r[0]: r[1] for r in old.execute("SELECT kind, SUM(CAST(ROUND(amount*100) AS INT)) FROM txns GROUP BY kind")}
    nk = {r[0]: r[1] for r in new.execute("SELECT kind, SUM(amount_p) FROM txn GROUP BY kind")}
    out["cash_by_kind_diff_pct"] = {k: _pct(ok.get(k) or 0, nk.get(k) or 0) for k in sorted(set(ok) | set(nk), key=str)}
    ocat = {r[0]: r[1] for r in old.execute("SELECT category, COUNT(*) FROM txns GROUP BY 1")}
    ncat = {r[0]: r[1] for r in new.execute("SELECT category, COUNT(*) FROM v_ledger GROUP BY 1")}
    out["rows_by_category_diff"] = {k: (ncat.get(k, 0) - ocat.get(k, 0)) for k in sorted(set(ocat) | set(ncat), key=str)
                                   if ncat.get(k, 0) != ocat.get(k, 0)}

    # ---- trades and holdings per instrument
    ot = defaultdict(lambda: [0, 0.0, 0])
    for r in old.execute("""SELECT asset, COUNT(*) n, SUM(CASE WHEN type='Sell' THEN -units WHEN type='Interest' THEN 0 ELSE units END) u,
                            SUM(CAST(ROUND(amount*100) AS INT)) a FROM trades GROUP BY asset"""):
        ot[imap.get(r["asset"], r["asset"])] = [r["n"], r["u"] or 0.0, r["a"] or 0]
    nt = {r[0]: [r[1], r[2] or 0.0, r[3] or 0] for r in new.execute(
        "SELECT instrument_id, COUNT(*), SUM(signed_units), SUM(amount_p) FROM v_trades GROUP BY 1")}
    ks = set(ot) | set(nt)
    units_same = [k for k in ks if abs(ot.get(k, [0, 0.0, 0])[1] - nt.get(k, [0, 0.0, 0])[1]) < 0.01]
    held = [k for k in ks if abs(ot.get(k, [0, 0.0, 0])[1]) > 1e-6 or abs(nt.get(k, [0, 0.0, 0])[1]) > 1e-6]
    out["trades"] = {"old": sum(v[0] for v in ot.values()), "new": sum(v[0] for v in nt.values()), "instruments": len(ks),
                     "instruments_same_units": len(units_same), "held_instruments": len(held),
                     "held_same_units": sum(1 for k in held if k in units_same)}
    cls = {r[0]: r[1] for r in new.execute("SELECT id, asset_class FROM instrument")}
    diff_units = defaultdict(int)
    for k in held:
        if k not in units_same:
            diff_units[cls.get(k, "unmapped")] += 1
    out["held_units_differ_by_class"] = dict(diff_units)
    # value at the same (latest cached) prices, so only units differ
    px = {r[0]: r[1] for r in new.execute("SELECT instrument_id, price FROM price p WHERE date = (SELECT MAX(date) FROM price q WHERE q.instrument_id = p.instrument_id)")}
    def val(t):
        return sum(v[1] * px[k] for k, v in t.items() if isinstance(k, int) and k in px)
    out["holdings_value_at_same_prices_diff_pct"] = _pct(val(ot), val(nt))
    byc = defaultdict(lambda: [0.0, 0.0])
    for k in ks:
        if isinstance(k, int) and k in px:
            byc[cls.get(k)][0] += ot.get(k, [0, 0.0, 0])[1] * px[k]
            byc[cls.get(k)][1] += nt.get(k, [0, 0.0, 0])[1] * px[k]
    out["value_diff_pct_by_class"] = {c: _pct(a, b) for c, (a, b) in byc.items() if a or b}
    out["trades_without_platform_pct"] = {
        "old": round(100 * old.execute("SELECT AVG(platform IS NULL OR platform='') FROM trades").fetchone()[0], 1),
        "new": round(100 * (new.execute("SELECT AVG(account_id IS NULL) FROM trade").fetchone()[0] or 0), 1)}

    # ---- balances, card dues, EPF/NPS, health
    ob = {amap.get(r[0]): r[1] for r in old.execute(
        "SELECT account, balance FROM account_balances a WHERE account_type='bank' AND ts=(SELECT MAX(ts) FROM account_balances b WHERE b.account=a.account)")}
    nb = {r[0]: r[1] for r in new.execute("SELECT account_id, balance_p FROM v_balances WHERE type IN ('bank','wallet')")}
    out["bank_latest_balance"] = {"accounts_old": len(ob), "accounts_new": len(nb),
                                  "equal": sum(1 for k in ob if k in nb and abs(round(ob[k] * 100) - nb[k]) <= 1),
                                  "equal_by_value": sorted(round(v * 100) for v in ob.values()) == sorted(nb.values())}
    oc = {amap.get(r[0]): r[1] for r in old.execute(
        "SELECT account, balance FROM account_balances a WHERE account_type='card_statement' AND ts=(SELECT MAX(ts) FROM account_balances b WHERE b.account=a.account AND b.account_type='card_statement')")}
    nc = {r[0]: r[1] for r in new.execute(
        "SELECT account_id, total_due_p FROM v_card_cycles c WHERE start_date=(SELECT MAX(start_date) FROM v_card_cycles d WHERE d.account_id=c.account_id)")}
    out["card_latest_due"] = {"cards_old": len(oc), "cards_new": len(nc), "equal": sum(1 for k in oc if k in nc and abs(round(oc[k] * 100) - nc[k]) <= 1)}
    starts = [r[0] for r in new.execute("SELECT start_date FROM v_card_cycles ORDER BY account_id, start_date")]
    accts = [r[0] for r in new.execute("SELECT account_id FROM v_card_cycles ORDER BY account_id, start_date")]
    pairs = [(a, b) for (a, b, x, y) in zip(starts, starts[1:], accts, accts[1:]) if x == y]
    out["card_cycles"] = {"cycles": len(starts), "notices": new.execute("SELECT COUNT(*) FROM card_notice").fetchone()[0],
                          "consecutive_under_25_days_pct": round(100 * sum(1 for a, b in pairs if (__import__("datetime").date.fromisoformat(b)
                                                                 - __import__("datetime").date.fromisoformat(a)).days < 25) / max(1, len(pairs)), 1)}
    out["card_cycles_with_due_date_pct"] = round(100 * (new.execute("SELECT AVG(due_date IS NOT NULL) FROM card_cycle").fetchone()[0] or 0), 1)
    for c in ("EPF", "NPS", "PPF", "P2P Lending"):
        a = old.execute("SELECT SUM(CASE WHEN type='Sell' THEN -units WHEN type='Interest' THEN 0 ELSE units END) FROM trades WHERE asset_class=?", (c,)).fetchone()[0] or 0
        b = new.execute("SELECT SUM(signed_units) FROM v_trades WHERE asset_class=?", (c,)).fetchone()[0] or 0
        out[f"{c}_units_diff_pct"] = _pct(a, b)
    out["unparsed"] = {"old": old.execute("SELECT COUNT(*) FROM unparsed").fetchone()[0], "new": new.execute("SELECT COUNT(*) FROM unparsed").fetchone()[0]}
    out["evidence_status"] = {"old": {r[0] or "pending": r[1] for r in old.execute("SELECT status, COUNT(*) FROM evidence GROUP BY 1")},
                              "new": {r[0] or "pending": r[1] for r in new.execute("SELECT status, COUNT(*) FROM evidence GROUP BY 1")}}
    out["links"] = {r[0]: {"eligible": r[1], "linked": r[2]} for r in new.execute("SELECT * FROM v_link_coverage")}
    out["kind_violations"] = {"old_card_debits_card_payment": old.execute(
        "SELECT COUNT(*) FROM txns WHERE account_type='card' AND direction='debit' AND kind='card_payment'").fetchone()[0],
        "new_total": new.execute("SELECT COUNT(*) FROM v_kind_violations").fetchone()[0]}
    out["months_with_gaps"] = new.execute("SELECT COUNT(*) FROM v_month_coverage WHERE gap=1").fetchone()[0]
    return out


def render(d, indent=0):
    lines = []
    for k, v in d.items():
        if isinstance(v, dict):
            lines.append(" " * indent + f"{k}:")
            lines.append(render(v, indent + 2))
        else:
            lines.append(" " * indent + f"{k}: {v}")
    return "\n".join(lines)


def gate(d, allow_held=0, tolerance_pct=0.5):
    """Cut-over gate (N1): the failures that block a switch. Returns a list of reasons; empty = pass."""
    bad = []
    if d["kind_violations"]["new_total"]:
        bad.append(f"{d['kind_violations']['new_total']} kind violations")
    n = d["trades"]["held_instruments"] - d["trades"]["held_same_units"]
    if n > allow_held:
        bad.append(f"{n} held instruments differ in units (allowed {allow_held})")
    for c, v in d["value_diff_pct_by_class"].items():
        if abs(v) > tolerance_pct:
            bad.append(f"holdings value differs {v}% in {c}")
    if d["card_latest_due"]["equal"] != d["card_latest_due"]["cards_old"]:
        bad.append("latest card dues differ")
    if not (d["bank_latest_balance"]["equal_by_value"] or d["bank_latest_balance"]["equal"] == d["bank_latest_balance"]["accounts_old"]):
        bad.append("latest bank balances differ")
    return bad
