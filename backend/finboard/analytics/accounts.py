"""Bank balances and credit-card positions (the cash and liability legs of net worth).

Rules:
  * An old balance is never dropped (RULINGS C9): it stays in every total with `as_of` and `stale: true`, and the
    overview lists it under "needs attention". Only a closed account (account.closed, or its key in config
    `accounts.closed`) leaves the totals.
  * Accounts not included in my finances (family accounts unless household / include_family) are left out (C18).
  * A card's `paid` comes from the card's own payment credits within the cycle (v_card_cycles, C15); the bank-side
    settlement link only says which account paid (`paid_from`).
"""
import datetime as dt

from . import store
from .periods import D

BANK_STALE_DAYS, CARD_STALE_DAYS = 30, 60


def _closed(row, settings):
    return bool(row.get("closed")) or row.get("account_key") in set((settings or {}).get("closed_accounts") or [])


def _included(row, include_family):
    return include_family or row.get("included", 1) == 1 or row.get("owner", "self") == "self"


def accounts(con, today=None, settings=None, include_family=False):
    """Bank/wallet: latest balance anchor rolled forward with every ledger row since; `anchor.error` is how far the
    roll-forward missed the latest anchor, counted from the one before (alerts don't report every debit).
    Card: latest statement cycle. outstanding = total due + spend since the statement - every card-side credit since
    (payments, refunds, reversals). Credits settle the bill first (as issuers apply them), so billed = total due - credits
    since the statement; when the card has restated what is still due on the bill (cycle.revised_due_p: "Remaining
    Amount of INR X is due"), billed = that figure - credits after it. unbilled = outstanding - billed. The restatement
    only splits the outstanding: a gap between it and the credits seen is something the card booked without an alert
    (an EMI conversion, a foreclosure), and the outstanding stays what the statement and the ledger show."""
    today = today or dt.date.today()
    out = []
    for b in store.balances_latest(con):
        if b["type"] not in ("bank", "wallet") or _closed(b, settings) or not _included(b, include_family):
            continue
        flow = store.account_flow(con, b["account_id"], b["as_of"])
        last = max(b["as_of"], flow["last"] or b["as_of"])
        hist = store.balance_history(con, b["account_id"])
        err = None
        # only the last stretch says anything about today's balance; a statement is measured from the one before it,
        # because an alert between them may quote the available balance (less a hold), not the ledger's
        prev = [h for h in hist[:-1] if h["kind"] != "alert"] if b["kind"] != "alert" else hist[:-1]
        for a, c in zip(prev[-1:], hist[-1:]):
            between = store.account_flow(con, b["account_id"], a["ts"])["net_p"] - store.account_flow(con, b["account_id"], c["ts"])["net_p"]
            err = abs(a["balance_p"] + between - c["balance_p"]) / 100
        days = (today - D(last[:10])).days
        out.append({"account_id": b["account_id"], "account_key": b["account_key"], "account": b["account"],
                    "account_type": "bank", "owner": b["owner"], "balance": (b["balance_p"] + flow["net_p"]) / 100,
                    "as_of": last, "ts": last, "days_since_update": days, "stale": days > BANK_STALE_DAYS,
                    "anchor": {"ts": b["as_of"], "balance": b["balance"], "kind": b["kind"], "txns_since": flow["n"],
                               "error": err}})
    latest, limit = {}, {}
    for c in store.card_cycles(con):
        if c["statement_date"] or c.get("start_date"):
            latest[c["account_id"]] = c                  # ordered by cycle start: the last one wins
        if c["credit_limit"] is not None:
            limit[c["account_id"]] = c["credit_limit"]   # the latest statement that states a limit
    cards = {c["account_id"]: c for c in store.ledger_card_accounts(con)}
    for aid, c in latest.items():
        cards[aid] = {"account_id": aid, "account_key": c["account_key"], "account": c["card"], "owner": c["owner"],
                      "included": c["included"], "closed": c["closed"]}
    for aid, meta in sorted(cards.items(), key=lambda x: x[1]["account"]):
        cyc = latest.get(aid)
        if _closed({**meta, **(cyc or {})}, settings) or not _included(meta, include_family):
            continue
        since = (cyc["statement_date"] or cyc["start_date"]) if cyc else (today - dt.timedelta(days=30)).isoformat()
        f = store.statement_flow(con, aid, since)
        due_p = (cyc["total_due_p"] or 0) if cyc else 0
        paid_p = cyc["paid_p"] if cyc else f["payments_p"]
        outstanding_p = max(0, due_p + f["debit_p"] - f["credit_p"])
        if cyc and cyc.get("revised_due_p") is not None and cyc.get("revised_at"):
            billed_p = max(0, cyc["revised_due_p"] - store.account_flow(con, aid, cyc["revised_at"])["credit_p"])
        else:
            billed_p = max(0, due_p - f["credit_p"])
        billed_p = min(billed_p, outstanding_p)
        unbilled_p = outstanding_p - billed_p
        last = store.account_last_ts(con, aid)
        ts = max(x for x in (last, since) if x)
        days = (today - D(ts[:10])).days
        out.append({"account_id": aid, "account_key": meta["account_key"], "account": meta["account"], "account_type": "card",
                    "owner": meta.get("owner"), "balance": (billed_p + unbilled_p) / 100, "as_of": ts, "ts": ts,
                    "days_since_update": days, "stale": days > CARD_STALE_DAYS,
                    "statement_due": due_p / 100 if cyc else None, "billed": billed_p / 100, "unbilled": unbilled_p / 100,
                    "statement_date": since[:10] if cyc else None, "due_date": cyc["due_date"] if cyc else None,
                    "min_due": cyc["min_due"] if cyc else None, "credit_limit": limit.get(aid),
                    "paid": paid_p / 100 if cyc else None, "paid_from": cyc["paid_from"] if cyc else None,
                    "cycle_status": cyc["status"] if cyc else None})
    return out


def liabilities(con, settings, recurring_streams=(), today=None, include_family=False, include_closed=False):
    """Cards (outstanding, billed/unbilled, due date, utilisation) and loans seen as EMI streams. Every non-closed
    card counts in the totals, stale ones included and flagged (C9).

    Due date and limit come from the card statements (v_card_cycles; the limit from the latest statement stating one).
    When a statement has no due date it is estimated as statement date + settings["card_due_days"]
    (`due_date_estimated`); a card with no stated limit has no utilisation."""
    today = today or dt.date.today()
    cards = []
    for a in accounts(con, today, settings, include_family):
        if a["account_type"] != "card":
            continue
        due, est = (D(a["due_date"][:10]), False) if a.get("due_date") else (None, False)
        if due is None and a["statement_date"]:
            due, est = D(a["statement_date"]) + dt.timedelta(days=int(settings.get("card_due_days", 20))), True
        lim = a.get("credit_limit")
        cards.append({**a, "outstanding": a["balance"],
                      "due_date": due.isoformat() if due else None, "due_date_estimated": est,
                      "days_to_due": (due - today).days if due else None,
                      "overdue_risk": bool(due and a["billed"] > 0 and (due - today).days < 0),
                      "limit": lim, "utilisation": (a["balance"] / lim) if lim else None})
    loans = [{"key": s["key"], "name": s["merchant"], "emi": s["amount"], "period": s["period"], "next": s["next"],
              "status": s["status"], "since": s["first"], "payments": s["count"], "account": s["account"]}
             for s in recurring_streams if s.get("type") == "emi" and s["status"] != "stopped"]
    total_lim = sum(c["limit"] for c in cards if c["limit"])
    shown = cards if include_closed else [c for c in cards if abs(c["outstanding"]) > 1.0]   # nothing owed: hidden
    return {"cards": shown, "loans": loans, "hidden_closed": len(cards) - len(shown),
            "totals": {"card_outstanding": sum(c["outstanding"] for c in cards),
                       "card_billed": sum(c["billed"] for c in cards), "card_unbilled": sum(c["unbilled"] for c in cards),
                       "monthly_emi": sum(l["emi"] for l in loans if l["period"] == "monthly"),
                       "utilisation": (sum(c["outstanding"] for c in cards if c["limit"]) / total_lim) if total_lim else None,
                       "stale_cards": sum(1 for c in cards if c["stale"])}}
