"""`finboard verify`: measure the ledger against independent truth (RULINGS C6, N2, N3). Results go to the Health page
(state k='verify'), and the independent checks gate a release (`finboard gate`).

Independent checks (disagreement measured BEFORE any authority correction; these gate cut-over):
  alert_rollforward      per bank account: previous alert-reported balance + ledger rows in between = the next
                         alert-reported balance (+-Rs 1). Pass when >= THRESHOLDS["alert_rollforward_share"] of the
                         account's pairs agree (accounts with < 10 pairs are skipped)
  cas_pre_correction     per instrument in the latest CAS (registrar and depository): units from the ledger WITHOUT
                         the trades that statement family made (registrar: trades a registrar CAS created; depository:
                         its adjustments) vs the CAS units at its date; mail, alerts and other documents (tradebooks,
                         exchange alerts) count, being independent of the CAS (agreement within
                         0.5 % or 0.01 units; purchases in the last SETTLEMENT_DAYS before the statement date may still be
                         in transit). Pass when the agreeing share >= THRESHOLDS["cas_pre_correction_share"];
                         the number and value of cas_adjust corrections are reported (value share <=
                         THRESHOLDS["cas_adjust_value_share"] of investments)
  networth_jumps         no day in networth_daily where |change in investment value - net contributions that day| >
                         THRESHOLDS["networth_jump"] x the previous day's value (N2). A market-priced class moving by
                         at most THRESHOLDS["price_move_class"] of itself (net of the money put into it that day, against
                         what it held plus what was bought) is a price move (explained); a larger one-day
                         move of a priced class is a price-feed glitch (failure). A jump on the date a valued class
                         (EPF/NPS/PPF) received a new valuation is listed as a revaluation for review, not a failure
  card_cycle_identity    next statement due = due - card payments + spend - other credits within the cycle (+-Rs 1);
                         only statements 25-35 days apart (closer rows are not two billing cycles)
Consistency checks (true by construction once resolve applied the authority; reported, not gating):
  mf_units_vs_cas, demat_vs_depository (ledger after correction vs the same CAS), bank_statement_rollforward
  (statement-line balances inside the statement's own window), networth_today (materialised vs live)
Coverage (information): statement coverage per account (months with a statement / months active), link coverage.

Usage: python -m finboard.analytics.verify [--db PATH] [--no-save]
"""
import datetime as dt
import json
import statistics

from . import portfolio, store

TOL_P = 100          # Rs 1 in paise
THRESHOLDS = {"alert_rollforward_share": 0.80, "cas_pre_correction_share": 0.90, "cas_adjust_value_share": 0.02,
              "networth_jump": 0.05, "price_move_class": 0.35, "card_cycle_share": 0.80}


def _check(name, kind, results, describe, gate=None):
    """ok True = passed, False = failed, None = not checkable (skipped). `gate` (bool) overrides "no failures"."""
    fails = [r for r in results if r.get("ok") is False]
    skipped = sum(1 for r in results if r.get("ok") is None)
    passed = len(results) - len(fails) - skipped
    return {"name": name, "kind": kind, "description": describe, "passed": passed, "failed": len(fails),
            "skipped": skipped, "pass": (not fails) if gate is None else gate, "failures": fails[:20]}


def _pct(vals, q):
    s = sorted(vals)
    return s[min(len(s) - 1, int(q * (len(s) - 1)))] if s else None


# ---------------------------------------------------------------- independent
def alert_rollforward(con):
    """Pairs of consecutive alert-reported balances per bank account. A miss equal (+-Rs 1) to one ledger row dated on
    either anchor's day is an ordering artefact (the bank's event order differs from alert arrival order): it is listed,
    not counted. Remaining misses mean rows the alert-built ledger lacks or has extra."""
    out = []
    for b in store.balances_latest(con):
        if b["type"] not in ("bank", "wallet"):
            continue
        anchors = [a for a in store.balance_history(con, b["account_id"]) if a["kind"] == "alert" and a["balance_p"] is not None]
        day_amounts = store.account_day_amounts(con, b["account_id"]) if len(anchors) > 1 else {}
        errs, ordering = [], 0
        for a, c in zip(anchors, anchors[1:]):
            between = store.account_flow(con, b["account_id"], a["ts"])["net_p"] - store.account_flow(con, b["account_id"], c["ts"])["net_p"]
            e = abs(a["balance_p"] + between - c["balance_p"])
            if e > TOL_P and any(abs(e - x) <= TOL_P for d in {a["ts"][:10], c["ts"][:10]} for x in day_amounts.get(d, ())):
                ordering += 1
                continue
            errs.append(e)
        if len(errs) < 10:
            out.append({"ok": None, "account": b["account_key"], "pairs": len(errs), "ordering": ordering})
            continue
        share = sum(1 for e in errs if e <= TOL_P) / len(errs)
        out.append({"ok": share >= THRESHOLDS["alert_rollforward_share"], "account": b["account_key"], "pairs": len(errs),
                    "ordering_pairs_listed": ordering, "share_within_1": round(share, 4),
                    "median_error": statistics.median(errs) / 100, "p90_error": _pct(errs, 0.9) / 100,
                    "over_1": sum(1 for e in errs if e > TOL_P)})
    return out


SETTLEMENT_DAYS = 3      # keep in step with v_reconciliation (store/schema.py)
SIGN = {"Buy": 1, "SIP": 1, "Bonus": 1, "Split": 1, "Sell": -1, "Interest": 0}


def cas_pre_correction(con, investments_value):
    trades = store.trades(con, include_family=True)
    made_by = {}                  # trade id -> kind of the document that created it
    for tid, kind in con.execute("""SELECT ts.trade_id, d.kind FROM trade_source ts JOIN source s ON s.id = ts.source_id
                                    JOIN document d ON d.id = s.document_id WHERE ts.role = 'created'"""):
        made_by[tid] = kind
    own = {"registrar": {"cas_mf"}, "depository": {"cas_demat"}}
    out = []
    for r in store.reconciliation(con):
        mine = [t for t in trades if t["instrument_key"] == r["instrument_key"] and (t.get("investor") or None) == (r.get("investor") or None)]
        # a bonus or split is sized from the ledger and the price feed's ratio, so it counts even when the statement placed it
        indep = [t for t in mine if (t["origin"] != "cas_adjust" or t["type"] in ("Bonus", "Split"))
                 and made_by.get(t["id"]) not in own.get(r["scope"], set()) - ({"cas_demat"} if t["type"] in ("Bonus", "Split") else set())]
        units = sum(SIGN.get(t["type"], 0) * t["units"] for t in indep if t["date"] <= r["as_of"])
        src = r["source_units"] or 0
        close = lambda u: abs(u - src) <= max(0.01, 0.005 * abs(src))
        ok = close(units)
        # same rule as v_reconciliation: units bought in the last SETTLEMENT_DAYS reach the folio/demat after the date
        cutoff = (dt.date.fromisoformat(r["as_of"][:10]) - dt.timedelta(days=SETTLEMENT_DAYS)).isoformat()
        settled = sum(SIGN.get(t["type"], 0) * t["units"] for t in indep if t["date"] <= cutoff)
        in_transit = not ok and close(settled)
        ok = ok or in_transit
        has_prov = bool(indep)
        reason = None if ok else ("no independent trades: known only from this statement" if not has_prov else
                                  "independent sources have more units than the statement" if units > src else
                                  "independent sources have fewer units than the statement")
        out.append({"ok": ok, "instrument": r["instrument_key"], "label": r["instrument"], "scope": r["scope"],
                    "as_of": r["as_of"], "statement_units": src, "provisional_units": round(units, 6), "reason": reason,
                    "note": "matches once in-flight allotments settle" if in_transit else None})
    adj = [t for t in trades if t["origin"] == "cas_adjust"]
    adj_value = sum(abs(t["amount"] or 0) for t in adj)
    checked = [x for x in out if x["ok"] is not None]
    share = sum(1 for x in checked if x["ok"]) / len(checked) if checked else None
    gate = (share is None or share >= THRESHOLDS["cas_pre_correction_share"]) and \
        (not investments_value or adj_value / investments_value <= THRESHOLDS["cas_adjust_value_share"])
    return out, {"agreeing_share": share, "cas_adjust_trades": len(adj), "cas_adjust_value": adj_value,
                 "cas_adjust_value_share": adj_value / investments_value if investments_value else None}, gate


def networth_jumps(con):
    """Unexplained day-on-day moves. A jump whose largest mover is a valued class (EPF/NPS/PPF) on a date that class
    has a new valuation is a revaluation: listed for review (ok None), not a failure."""
    rows = store.networth_daily(con)
    val_dates = {(v["asset_class"], v["as_of"][:10]) for v in store.valuations(con)}
    trades = store.trades(con, include_family=True)
    trade_days = {(t["asset_class"], t["date"]) for t in trades}
    # new money into each class that day (buys minus sells, paise): a class's move net of it is its price move
    put_in = {}
    for t in trades:
        if t["type"] in ("Buy", "SIP", "Sell") and t["amount"] is not None:
            k = (t["asset_class"], t["date"])
            put_in[k] = put_in.get(k, 0) + (-1 if t["type"] == "Sell" else 1) * round(t["amount"] * 100)
    out = []
    for a, b in zip(rows, rows[1:]):
        if not a["invested_value_p"]:
            continue
        dv = b["invested_value_p"] - a["invested_value_p"]
        dc = (b["contributions_p"] or 0) - (a["contributions_p"] or 0)
        rel = (dv - dc) / a["invested_value_p"]
        if abs(rel) > THRESHOLDS["networth_jump"]:
            moves = {k: b["by_class"].get(k, 0) - a["by_class"].get(k, 0) - put_in.get((k, b["date"]), 0)
                     for k in set(a["by_class"]) | set(b["by_class"])}
            top = max(moves, key=lambda k: abs(moves[k])) if moves else None
            prev_cls = (a["by_class"].get(top) or 0) + max(0, put_in.get((top, b["date"]), 0))   # held + bought that day
            cls_rel = moves[top] / prev_cls if prev_cls else None
            carries = top is not None and abs(moves[top]) >= 0.5 * abs(dv - dc)
            if carries and top not in portfolio.VALUED and cls_rel is not None and abs(cls_rel) <= THRESHOLDS["price_move_class"]:
                continue                     # a market-priced class moving with its prices: explained
            reval = (top, b["date"]) in val_dates
            traded = (top, b["date"]) in trade_days or (top, a["date"]) in trade_days
            out.append({"ok": None if reval else False, "date": b["date"], "unexplained_share": round(rel, 4),
                        "largest_class_move": top, "explained_by": "valuation" if reval else None,
                        "likely_cause": None if reval else ("trade day: fill price differs from the price feed (units x "
                                                             "(feed - fill)); check the instrument's price mapping"
                                                             if traded else "price or valuation discontinuity")})
    return out + [{"ok": True, "days": len(rows)}]


def card_cycles(con):
    out = []
    cyc = store.card_cycles(con)
    for a, b in zip(cyc, cyc[1:]):
        if a["account_id"] != b["account_id"]:
            continue
        if not a["statement_date"] or not b["statement_date"]:
            out.append({"ok": None, "account": a["account_key"], "reason": "cycle without a statement date"})
            continue
        days = (dt.date.fromisoformat(b["statement_date"][:10]) - dt.date.fromisoformat(a["statement_date"][:10])).days
        if not 25 <= days <= 35:
            out.append({"ok": None, "account": a["account_key"], "statement": b["statement_date"], "spacing_days": days})
            continue
        f0 = store.account_flow(con, a["account_id"], a["statement_date"] + "T23:59:59")
        f1 = store.account_flow(con, a["account_id"], b["statement_date"] + "T23:59:59")
        debit, credit = f0["debit_p"] - f1["debit_p"], f0["credit_p"] - f1["credit_p"]
        diff = b["total_due_p"] - (a["total_due_p"] + debit - credit)
        out.append({"ok": abs(diff) <= TOL_P, "account": a["account_key"], "statement": b["statement_date"],
                    "difference": diff / 100})
    return out


# ---------------------------------------------------------------- consistency (by construction)
def reconciliation(con, scope):
    return [{"ok": bool(r["ok"]), "instrument": r["instrument_key"], "label": r["instrument"], "as_of": r["as_of"],
             "statement_units": r["source_units"], "ledger_units": r["ledger_units"], "investor": r["investor"]}
            for r in store.reconciliation(con) if r["scope"] == scope]


def _window(a):
    """The days a statement anchor's document covers; a balance-only statement states its month's closing balance."""
    if not a.get("document_to"):
        return None, None
    lo = a["document_to"][:8] + "01" if a.get("document_kind") == "bank_balance" else a["document_from"] or a["document_to"]
    return lo, a["document_to"]


def statement_rollforward(con):
    """Consecutive statement balances roll forward with the ledger rows between them, within one statement and across
    statements that follow on from each other. Two statements with a gap between them (a month with no statement) are
    not checkable: the ledger there rests on alerts alone, which alert_rollforward measures."""
    out = []
    for b in store.balances_latest(con):
        if b["type"] not in ("bank", "wallet"):
            continue
        anchors = store.statement_anchors(con, b["account_id"])
        for a, c in zip(anchors, anchors[1:]):
            (_, a_to), (c_from, _) = _window(a), _window(c)
            if a.get("document_id") != c.get("document_id") and a_to and c_from and \
                    dt.date.fromisoformat(c_from) > dt.date.fromisoformat(a_to) + dt.timedelta(days=1):
                out.append({"ok": None, "account": b["account_key"], "from": a["ts"], "to": c["ts"],
                            "reason": f"no statement for {(dt.date.fromisoformat(a_to) + dt.timedelta(days=1)).isoformat()} to "
                                      f"{(dt.date.fromisoformat(c_from) - dt.timedelta(days=1)).isoformat()}"})
                continue
            between = store.account_flow(con, b["account_id"], a["ts"])["net_p"] - store.account_flow(con, b["account_id"], c["ts"])["net_p"]
            diff = a["balance_p"] + between - c["balance_p"]
            out.append({"ok": abs(diff) <= TOL_P, "account": b["account_key"], "from": a["ts"], "to": c["ts"],
                        "difference": diff / 100})
    return out


def networth_today(con, p, today):
    rows = store.networth_daily(con, today.isoformat())
    if not rows:
        if not store.trades(con, limit=1, include_family=True):
            return [{"ok": None, "reason": "no investments yet"}]
        return [{"ok": False, "reason": "networth_daily has no row for today (materialize has not run)"}]
    diff = rows[-1]["invested_value_p"] - round(p["investments"] * 100)
    return [{"ok": abs(diff) <= TOL_P, "date": rows[-1]["date"], "difference": diff / 100}]


def statement_coverage(con):
    acc = {}
    for c in store.month_coverage(con):
        a = acc.setdefault(c["account_key"], {"account": c["account_key"], "label": c["account"], "months_active": 0,
                                              "months_with_statement": 0})
        if c["rows"]:
            a["months_active"] += 1
        a["months_with_statement"] += c["statement_covered"]
    for a in acc.values():
        a["share"] = a["months_with_statement"] / a["months_active"] if a["months_active"] else None
    return sorted(acc.values(), key=lambda a: a["account"])


def run(con, today=None, save=True):
    today = today or dt.date.today()
    p = portfolio.compute(con, today=today)
    cas_rows, cas_stats, cas_gate = cas_pre_correction(con, p["investments"])
    cards = card_cycles(con)
    checkable = [c for c in cards if c["ok"] is not None]
    card_share = sum(1 for c in checkable if c["ok"]) / len(checkable) if checkable else None
    alerts = alert_rollforward(con)
    checks = [
        _check("alert_rollforward", "independent", alerts,
               f"alert balance = previous alert balance + rows between (+-Rs 1) for >= {THRESHOLDS['alert_rollforward_share']:.0%} of pairs per account"),
        {**_check("cas_pre_correction", "independent", cas_rows,
                  "units without document/cas_adjust trades vs the latest CAS (0.5 % or 0.01 units)", cas_gate), **cas_stats},
        _check("networth_jumps", "independent", networth_jumps(con),
               f"no day with an investment-value change beyond contributions above {THRESHOLDS['networth_jump']:.0%}"),
        {**_check("card_cycle_identity", "independent", cards,
                  "next due = due + spend - credits within the cycle (+-Rs 1), statements 25-35 days apart",
                  card_share is None or card_share >= THRESHOLDS["card_cycle_share"]), "agreeing_share": card_share},
        _check("mf_units_vs_cas", "consistency", reconciliation(con, "registrar"), "ledger after correction vs registrar CAS"),
        _check("demat_vs_depository", "consistency", reconciliation(con, "depository"), "ledger after correction vs depository CAS"),
        _check("bank_statement_rollforward", "consistency", statement_rollforward(con), "statement-line balances inside the statement window"),
        _check("networth_today", "consistency", networth_today(con, p, today), "materialised series today = live valuation (+-Rs 1)"),
    ]
    out = {"ran_at": dt.datetime.now().isoformat(timespec="seconds"), "thresholds": THRESHOLDS, "checks": checks,
           "cutover_ready": all(c["pass"] for c in checks if c["kind"] == "independent"),
           "passed": sum(c["passed"] for c in checks), "failed": sum(c["failed"] for c in checks),
           "statement_coverage": statement_coverage(con), "link_coverage": store.link_coverage(con)}
    if save:
        store.write_state(con, "verify", json.dumps(out, default=str))
    return out


def main(argv=None):
    import argparse
    import sqlite3
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", help="database file (default: FINBOARD_DB / data/finboard.db)")
    ap.add_argument("--no-save", action="store_true", help="don't record the result in state")
    a = ap.parse_args(argv)
    from ..store.pipeline import db_path
    con = sqlite3.connect(a.db or str(db_path()))
    con.row_factory = sqlite3.Row
    out = run(con, save=not a.no_save)
    con.commit()
    for c in out["checks"]:
        print(f"{'PASS' if c['pass'] else 'FAIL'}  {c['kind']:<11} {c['name']:<26} {c['passed']} passed, {c['failed']} failed, "
              f"{c['skipped']} skipped")
    for l in out["link_coverage"]:
        print(f"      link {l['kind']:<30} {l['linked']}/{l['eligible']}")
    print("all independent checks pass" if out["cutover_ready"] else "independent checks open (data-quality items, see Health)")
    return 0 if out["cutover_ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
