"""The single seam between analytics and storage. Reads only the schema v3 read API (docs/SCHEMA.md section 5 views)
and writes only the analytics-owned derived tables (networth_daily, recurring_stream, snapshot). Returns plain dicts.

REQUIRED is the contract: every view and column analytics reads. The API checks it on each request (missing()) and
answers 503 with the list instead of computing figures from a partial schema (RULINGS C5).

Money: ledger rows keep integer paise (`amount_p`) and analytics sums integers (RULINGS C10). Balances, card cycles,
valuations and trades are converted to rupees here for the valuation engine, whose units x price maths is fractional
by nature; the API rounds to paise at the boundary.
Identity: instruments are keyed by `instrument_key` (names are display labels and need not be unique); accounts by
`account_key`; merchants and categories by id (RULINGS C27).
"""
import datetime as dt
import json
import re

LEDGER_COLS = ("id", "uid", "ts", "date", "month", "account_id", "account_key", "account", "account_type", "owner",
               "included", "institution", "direction", "amount_p", "currency", "amount_orig", "kind", "category_id",
               "category", "category_group_id", "category_group", "essential", "merchant_id", "merchant_key", "merchant",
               "merchant_kind", "rail", "origin", "internal", "link_kind", "linked_txn_id", "linked_trade_id", "refunded_p", "balance_after_p")
TRADE_COLS = ("id", "uid", "date", "instrument_id", "instrument_key", "instrument", "asset_class", "sub_class", "isin",
              "account_id", "platform_key", "platform", "owner", "included", "investor", "type", "units", "price", "amount_p", "origin",
              "estimated", "note", "funded_by_txn_id")
STREAM_COLS = ("stream_key", "direction", "type", "merchant_id", "merchant_label", "category_id", "account_id", "rail",
               "period", "period_days", "amount_p", "last_amount_p", "amount_change_p", "count", "first_date", "last_date",
               "next_date", "status", "monthly_equiv_p", "computed_at")
REQUIRED = {
    "v_ledger": LEDGER_COLS,
    "v_trades": TRADE_COLS,
    "v_prices": ("instrument_key", "instrument", "date", "price"),
    "v_valuations": ("instrument_key", "instrument", "asset_class", "as_of", "value_p", "contributed_p", "kind"),
    "v_epf_transfers": ("member", "date", "amount_p"),
    "v_epf_contributions": ("member", "date", "amount_p"),
    "v_reconciliation": ("instrument_key", "instrument", "platform", "scope", "as_of", "source_units", "ledger_units", "ok"),
    "v_balances": ("account_id", "account_key", "account", "type", "owner", "included", "closed", "balance_p", "as_of", "kind"),
    "v_balance_history": ("account_id", "ts", "balance_p", "kind"),
    "v_card_cycles": ("account_id", "account_key", "card", "owner", "included", "closed", "statement_date", "start_date", "due_date",
                      "total_due_p", "min_due_p", "credit_limit_p", "paid_p", "paid_date", "payments", "linked_payments",
                      "paid_from", "next_statement_date", "status"),
    "v_link_coverage": ("kind", "eligible", "linked"),
    "v_kind_violations": ("id", "date", "account", "direction", "kind", "amount_p"),
    "v_month_coverage": ("account_id", "account_key", "account", "month", "rows", "statement_covered", "gap"),
    "v_provenance": ("entity", "entity_id", "entity_uid", "role", "source_kind", "channel", "received", "sender", "subject",
                     "file_name"),
    "v_jobs": ("job", "last_run", "last_ok", "failures_24h"),
    "v_unparsed": ("received", "sender", "subject", "snippet", "reason", "channel", "body"),
    "v_sender_coverage": ("channel", "sender", "messages", "produced", "not_understood"),
    "v_documents": ("kind", "date_from", "date_to", "docs", "rows"),
    "snapshot": ("date", "json"),
    "networth_daily": ("date", "invested_value_p", "cost_p", "contributions_p", "cash_p", "card_outstanding_p", "total_p",
                       "by_class"),
    "recurring_stream": STREAM_COLS,
    "recurring_member": ("stream_key", "txn_uid"),
}


def missing(con):
    """['view' or 'view.column', ...] that REQUIRED needs and the database lacks (empty = usable)."""
    out = []
    for name, cols in REQUIRED.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({name})")}
        if not have:
            out.append(name)
        else:
            out += [f"{name}.{c}" for c in cols if c not in have]
    return out


def _rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args)]


def _end_excl(end):
    return (dt.date.fromisoformat(str(end)[:10]) + dt.timedelta(days=1)).isoformat()


def R(p):
    return None if p is None else p / 100.0


# ---------------------------------------------------------------- ledger (v_ledger)
def txns(con, start=None, end=None, include_family=False):
    """Real money movements in [start, end] (inclusive dates), oldest first; `amount_p` is integer paise.
    Accounts not included in my finances (family, unless household/include_family) are left out (RULINGS C18)."""
    sql, args = f"SELECT {', '.join(LEDGER_COLS)} FROM v_ledger WHERE 1=1", []
    if not include_family:
        sql += " AND (included = 1 OR owner = 'self')"
    if start:
        sql += " AND ts >= ?"
        args.append(str(start)[:10])
    if end:
        sql += " AND ts < ?"
        args.append(_end_excl(end))
    return _rows(con, sql + " ORDER BY ts, id", args)


def txn_span(con):
    r = con.execute("SELECT MIN(ts) a, MAX(ts) b, COUNT(*) n FROM v_ledger").fetchone()
    return (r["a"], r["b"], r["n"])


def statement_flow(con, account_id, statement_date):
    """account_flow after a card statement. When the statement's own lines are known, a purchase alerted on the
    statement date that it does not list was posted too late for it: the next statement bills it, so it is owed on top."""
    after = statement_date[:10] + "T23:59:59"
    f = account_flow(con, account_id, after)
    r = con.execute("""WITH l AS (SELECT * FROM v_ledger WHERE account_id=:a AND date BETWEEN date(:s, '-45 day') AND :s)
                       SELECT COUNT(*) n, COALESCE(SUM(amount_p), 0) p, MAX(ts) last FROM l
                       WHERE billed_on IS NULL AND direction='debit' AND origin='alert' AND date = :s
                         AND EXISTS (SELECT 1 FROM l WHERE billed_on = :s)""",
                    {"a": account_id, "s": statement_date[:10]}).fetchone()
    if r["n"]:
        f.update(n=f["n"] + r["n"], net_p=f["net_p"] - r["p"], debit_p=f["debit_p"] + r["p"], last=max(f["last"] or "", r["last"]))
    return f


def account_flow(con, account_id, after_ts):
    """Rows and sums (integer paise) on one account strictly after a timestamp (balance roll-forward, card cycles).
    `payments_p` are card-side credits of kind card_payment: the card's own record of being paid (RULINGS C15).
    A card row a statement bills counts in that statement's cycle (after the timestamp's day when billed later), whatever
    its own date: a cashback alerted the day after the statement date, a purchase on the statement date billed next."""
    r = con.execute("""SELECT COUNT(*) n,
                              COALESCE(SUM(CASE WHEN direction='credit' THEN amount_p ELSE -amount_p END),0) net_p,
                              COALESCE(SUM(CASE WHEN direction='debit' THEN amount_p ELSE 0 END),0) debit_p,
                              COALESCE(SUM(CASE WHEN direction='credit' THEN amount_p ELSE 0 END),0) credit_p,
                              COALESCE(SUM(CASE WHEN direction='credit' AND kind='card_payment' THEN amount_p ELSE 0 END),0) payments_p,
                              MAX(ts) last
                       FROM v_ledger WHERE account_id=? AND CASE WHEN billed_on IS NULL THEN ts > ? ELSE billed_on > substr(?, 1, 10) END""",
                    (account_id, after_ts, after_ts)).fetchone()
    return dict(r)


def included_account_keys(con, include_family=False):
    w = "" if include_family else " WHERE included = 1 OR owner = 'self'"
    return {r[0] for r in con.execute(f"SELECT DISTINCT account_key FROM v_ledger{w}")}


def account_day_amounts(con, account_id):
    """date -> [amount_p, ...] of one account's ledger rows (ordering checks in verify)."""
    out = {}
    for r in con.execute("SELECT date, amount_p FROM v_ledger WHERE account_id=?", (account_id,)):
        out.setdefault(r[0], []).append(r[1])
    return out


def account_last_ts(con, account_id):
    return con.execute("SELECT MAX(ts) t FROM v_ledger WHERE account_id=?", (account_id,)).fetchone()["t"]


def ledger_card_accounts(con):
    return _rows(con, """SELECT DISTINCT account_id, account_key, account, owner, included FROM v_ledger
                         WHERE account_type='card'""")


def ledger_row(con, txn_id):
    r = con.execute(f"SELECT {', '.join(LEDGER_COLS)} FROM v_ledger WHERE id=?", (txn_id,)).fetchone()
    return dict(r) if r else None


# ---------------------------------------------------------------- investments
def trades(con, instrument=None, asset_class=None, platform=None, limit=None, asc=False, include_family=False):
    """Trade rows in rupees. `asset` = instrument_key (the engine's identity), `name` = display name.
    asc=True gives replay order (same-day buys before sells)."""
    sql, args = [], []
    for col, v in (("instrument_key", instrument), ("asset_class", asset_class), ("platform_key", platform)):
        if v:
            sql.append(f"{col} = ?")
            args.append(v)
    if not include_family:
        sql.append("(included IS NULL OR included = 1 OR owner = 'self')")
    w = (" WHERE " + " AND ".join(sql)) if sql else ""
    order = "date, CASE type WHEN 'Sell' THEN 1 ELSE 0 END, id" if asc else "date DESC, id DESC"
    q = f"SELECT {', '.join(TRADE_COLS)} FROM v_trades{w} ORDER BY {order}"
    if limit:
        q += f" LIMIT {max(1, min(int(limit), 5000))}"
    out = _rows(con, q, args)
    for t in out:
        t["asset"], t["name"], t["amount"], t["source"] = t["instrument_key"], t["instrument"], R(t["amount_p"]), t["origin"]
    return out



def trade_units(con, include_family=False):
    """Every trade's date and signed units, with its instrument. Same household filter as `trades`."""
    w = "" if include_family else " WHERE (t.included IS NULL OR t.included = 1 OR t.owner = 'self')"
    return _rows(con, f"""SELECT t.id, t.instrument_key, t.instrument, t.asset_class, t.date, t.signed_units, t.amount_p
                          FROM v_trades t{w} ORDER BY t.date, t.id""")


def price_rows(con):
    """All prices keyed by instrument_key, ordered (the valuation engine's price book)."""
    return _rows(con, "SELECT instrument_key AS asset, date, price FROM v_prices ORDER BY instrument_key, date")


def prices(con, instrument_key, since):
    return _rows(con, "SELECT date, price FROM v_prices WHERE instrument_key=? AND date>=? ORDER BY date",
                 (instrument_key, since))


def benchmark(con):
    """(name, [(date, NAV)]) of the index fund results are compared with; an empty series until the price job fetched it."""
    r = con.execute("SELECT v FROM state WHERE k='benchmark'").fetchone()
    b = json.loads(r["v"]) if r and r["v"] else {}
    return b.get("name"), [(x[0], x[1]) for x in con.execute("SELECT date, rate FROM fx WHERE pair=? ORDER BY date", (b.get("pair"),))]


def latest_price_date(con):
    return con.execute("SELECT MAX(date) d FROM v_prices").fetchone()["d"]


def valuations(con):
    """Dated values (rupees) for EPF/NPS/PPF-style instruments, keyed by instrument_key."""
    out = _rows(con, "SELECT * FROM v_valuations ORDER BY instrument_key, as_of")
    for v in out:
        v["instrument"], v["value"], v["contributed"] = v["instrument_key"], R(v["value_p"]), R(v["contributed_p"])
    return out


def epf_transfers(con):
    """EPF money moved out of a member ID into a later one: [{member, date, amount}] (rupees)."""
    out = _rows(con, "SELECT * FROM v_epf_transfers ORDER BY date, member")
    paid = _rows(con, "SELECT member, date, amount_p FROM v_epf_contributions ORDER BY date")
    for t in out:
        t["amount"] = R(t["amount_p"])
        # the member's own contributions up to the move (the moved amount includes them)
        t["contributions"] = [(c["date"], R(c["amount_p"])) for c in paid if c["member"] == t["member"] and c["date"] <= t["date"]]
    return out


def reconciliation(con):
    return _rows(con, "SELECT * FROM v_reconciliation ORDER BY instrument")


# ---------------------------------------------------------------- balances, cards, links
def balances_latest(con):
    out = _rows(con, "SELECT * FROM v_balances ORDER BY account")
    for b in out:
        b["balance"] = R(b["balance_p"])
    return out


def statement_anchors(con, account_id):
    """An account's statement balances with the statement each came from (verify's roll-forward)."""
    return _rows(con, """SELECT ts, balance_p, document_id, document_kind, document_from, document_to FROM v_balance_history
                         WHERE account_id=? AND kind='statement' ORDER BY ts""", (account_id,))


def balance_history(con, account_id):
    out = _rows(con, "SELECT ts, balance_p, kind FROM v_balance_history WHERE account_id=? ORDER BY ts", (account_id,))
    for b in out:
        b["balance"] = R(b["balance_p"])
    return out


def card_cycles(con):
    out = _rows(con, "SELECT * FROM v_card_cycles ORDER BY card, COALESCE(statement_date, start_date)")
    for c in out:
        for k in ("total_due", "min_due", "credit_limit", "paid"):
            c[k] = R(c[k + "_p"])
    return out


def link_coverage(con):
    return _rows(con, "SELECT kind, eligible, linked FROM v_link_coverage")


def kind_violations(con):
    return _rows(con, "SELECT * FROM v_kind_violations ORDER BY date DESC LIMIT 200")


# ---------------------------------------------------------------- series and coverage
def month_coverage(con):
    return _rows(con, "SELECT * FROM v_month_coverage ORDER BY account, month")


def snapshots(con):
    return {r["date"]: json.loads(r["json"]) for r in con.execute("SELECT date, json FROM snapshot ORDER BY date")}


def write_snapshot(con, date, data):
    con.execute("INSERT OR REPLACE INTO snapshot(date, json) VALUES(?, ?)", (date, json.dumps(data)))


def networth_daily(con, start=None):
    out = _rows(con, "SELECT * FROM networth_daily WHERE date >= ? ORDER BY date", (str(start or "0000")[:10],))
    for r in out:
        r["by_class"] = json.loads(r["by_class"]) if r.get("by_class") else {}
    return out


def write_networth_daily(con, rows, since=None):
    """Replace the materialised series (rows in paise) from `since` (all when None). Runs inside the caller's
    transaction."""
    if since:
        con.execute("DELETE FROM networth_daily WHERE date >= ?", (str(since)[:10],))
    else:
        con.execute("DELETE FROM networth_daily")
    con.executemany("""INSERT INTO networth_daily(date, invested_value_p, cost_p, contributions_p, cash_p, card_outstanding_p,
                                                  total_p, by_class)
                       VALUES (:date, :invested_value_p, :cost_p, :contributions_p, :cash_p, :card_outstanding_p, :total_p,
                               :by_class)""",
                    [{**r, "by_class": json.dumps(r["by_class"], sort_keys=True)} for r in rows])


def recurring_streams(con):
    """Materialised streams with their member transaction uids."""
    out = _rows(con, f"SELECT {', '.join(STREAM_COLS)} FROM recurring_stream ORDER BY stream_key")
    members = {}
    for r in con.execute("SELECT stream_key, txn_uid FROM recurring_member ORDER BY stream_key, txn_uid"):
        members.setdefault(r[0], []).append(r[1])
    for r in out:
        r["txn_uids"] = members.get(r["stream_key"], [])
    return out


def write_recurring(con, rows):
    """Replace the materialised recurring streams; `stream_key` is the stable identity (no surrogate id)."""
    con.execute("DELETE FROM recurring_member")
    con.execute("DELETE FROM recurring_stream")
    con.executemany(f"INSERT INTO recurring_stream({', '.join(STREAM_COLS)}) VALUES ({', '.join(':' + c for c in STREAM_COLS)})",
                    rows)
    con.executemany("INSERT INTO recurring_member(stream_key, txn_uid) VALUES (?, ?)",
                    [(r["stream_key"], u) for r in rows for u in r["txn_uids"]])


def write_state(con, k, v):
    con.execute("INSERT INTO state(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (k, v))


def read_state_json(con, k):
    r = con.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
    return json.loads(r["v"]) if r and r["v"] else None


def ledger_version(con):
    r = con.execute("SELECT v FROM state WHERE k='ledger_version'").fetchone()
    return r["v"] if r else None


FEED_CADENCE_S = {"mail": 3600, "sms": 900, "prices": 26 * 3600}


def feed_state(con, now=None):
    """Freshness per capture feed as datetimes (RULINGS C4/N8): mail and SMS from their sync cursors, prices from the
    finish time of the price job. Each feed is judged against its own cadence: lag = age / expected (prices allow a
    weekend). A feed that has never reported has lag None and ranks as the oldest."""
    now = now or dt.datetime.now()
    at = {}
    for feed, k in (("mail", "gmail_last_sync"), ("sms", "sms_last_sync")):
        r = con.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
        at[feed] = r["v"] if r else None
    r = con.execute("SELECT MAX(last_run) t FROM v_jobs WHERE job IN ('live', 'prices')").fetchone()
    at["prices"] = r["t"] if r else None
    out = {}
    for feed, ts in at.items():
        when = None
        if ts:
            try:
                when = dt.datetime.fromisoformat(str(ts)[:19])
            except ValueError:
                when = None
        expected = FEED_CADENCE_S[feed]
        if feed == "prices" and now.weekday() in (0, 6):          # Sunday/Monday: Friday's close is current
            expected += 48 * 3600
        age = (now - when).total_seconds() if when else None
        out[feed] = {"at": when.isoformat(timespec="seconds") if when else None, "age_seconds": age,
                     "expected_seconds": expected, "lag": (age / expected) if age is not None else None,
                     "late": age is None or age > expected}
    return out


def oldest_feed(feeds):
    """The feed with the worst relative lag; one that never reported wins."""
    if not feeds:
        return None
    return max(feeds, key=lambda k: float("inf") if feeds[k]["lag"] is None else feeds[k]["lag"])


def cursor_reset(con):
    r = con.execute("SELECT v FROM state WHERE k='sms_cursor_reset'").fetchone()
    return r["v"] if r else None


# ---------------------------------------------------------------- provenance and data health
def provenance(con, entity, entity_id):
    return _rows(con, """SELECT role, source_kind, channel, received, sender, subject, file_name FROM v_provenance
                         WHERE entity=? AND entity_id=? ORDER BY role, received""", (entity, entity_id))


def _sender(sender, channel):
    """A sender for display: an address as its domain only (a person may forward mail), anything else masked."""
    from ..core.redact import mask
    s = (sender or "").strip()
    m = re.search(r"@([A-Za-z0-9.-]+)", s)
    if m and m.group(1).lower().endswith(".sms"):                     # an SMS header (sources/sms.py): "JD-BANK"
        return mask(m.group(1)[:-4].upper())
    return f"@{m.group(1).lower()}" if m else mask(s)


_FORMATS = {}


def unparsed_formats(con, private=(), limit=100):
    """Messages no parser understood, grouped by sender and masked format: one row per distinct wording, with a
    masked sample. Personal details never leave this function unmasked (core/redact.py). Masking hundreds of long mails
    takes a second, so the result is kept until the queue itself changes."""
    ids = tuple(r[0] for r in con.execute("SELECT raw_message_id FROM unparsed ORDER BY raw_message_id"))
    db = con.execute("PRAGMA database_list").fetchone()[2]
    key = (db, hash(ids), tuple(sorted(private)), limit)
    if key not in _FORMATS or not db:                  # an unnamed (in-memory) database has no identity to keep it by
        _FORMATS.clear()
        _FORMATS[key] = _unparsed_formats(con, private, limit)
    return _FORMATS[key]


def _unparsed_formats(con, private, limit):
    from ..core.redact import mask, readable, template
    groups = {}
    for r in con.execute("SELECT received, sender, subject, body, reason, channel FROM v_unparsed ORDER BY received DESC"):
        sender = _sender(r["sender"], r["channel"])
        subject = mask(r["subject"], private) if r["channel"] != "sms" else ""
        text = readable(r["body"])
        key = (r["channel"], sender, template(subject, private), template(text[:400], private)[:160])
        g = groups.get(key)
        if g is None:
            groups[key] = g = {"channel": r["channel"], "sender": sender, "subject": subject, "reason": r["reason"],
                               "sample": mask(text[:1200], private), "count": 0, "first": r["received"],
                               "last": r["received"]}
        g["count"] += 1
        g["first"] = min(g["first"] or "", r["received"] or "") or None
    return sorted(groups.values(), key=lambda g: (-g["count"], g["last"] or ""))[:limit]


def health(con, private=()):
    """Data health. Unrecognised messages are returned masked (core/redact.py), with `private` = config_words()."""
    from ..core.redact import mask
    unparsed = _rows(con, "SELECT received, sender, subject, snippet, reason, channel FROM v_unparsed ORDER BY received DESC LIMIT 200")
    for r in unparsed:
        r.update(sender=_sender(r["sender"], r["channel"]), subject=mask(r["subject"], private),
                 snippet=mask(r["snippet"], private))
    return {"jobs": _rows(con, "SELECT * FROM v_jobs ORDER BY job"),
            "unparsed": unparsed,
            "unparsed_formats": unparsed_formats(con, private),
            "unparsed_count": con.execute("SELECT COUNT(*) FROM v_unparsed").fetchone()[0],
            "unparsed_recent": con.execute("SELECT COUNT(*) FROM v_unparsed WHERE received >= date('now', '-90 day')").fetchone()[0],
            "coverage": _rows(con, "SELECT * FROM v_sender_coverage ORDER BY not_understood DESC, messages DESC LIMIT 200"),
            "documents": _rows(con, "SELECT * FROM v_documents ORDER BY date_to DESC LIMIT 200"),
            "link_coverage": link_coverage(con), "kind_violations": kind_violations(con)}
