"""Local dashboard API and SPA host: http://127.0.0.1:8765 (bound to localhost only).

The contract is documented in docs/API.md. Every endpoint is a GET returning JSON; errors are
{"error": "..."} with HTTP 400 (bad parameter) or 404 (unknown resource). Money is INR (rupees, float).
"""
import copy
import datetime as dt
import os
import threading
import time

from flask import Flask, g, jsonify, request, send_from_directory

from ..analytics import cashflow, frame, goals, hierarchy, investments, moves, portfolio, recurring, store, summary, yearly
from ..analytics.accounts import accounts, liabilities
from ..analytics.periods import add_months, month_keys, resolve as resolve_period
from ..analytics.taxonomy import RAIL_LABELS, Taxonomy, settings as load_settings
from . import rules, schemas, setup
from ..core.config import ROOT, load_config

app = Flask(__name__, static_folder=None)
# The built React bundle (`npm run build` in frontend/). Without a build, a static "UI not built" page is served.
DIST = ROOT / "frontend" / "dist"

_cache = {}
_lock = threading.Lock()
PORTFOLIO_TTL, RESPONSE_TTL, HISTORY_TTL = 30, 60, 1800
# One request computes at a time. SQLite hands Python's interpreter lock back on every row, so a dozen requests computing
# together (a page load asks for that many) wait on each other for each row and took 30 s for 4 s of work.
_work = threading.Lock()
_responses = {}
UNQUEUED = {"/api/health", "/api/version"}         # polled, and cheap: never wait behind a page load


class BadRequest(ValueError):
    pass


def port():
    return int(os.environ.get("FIN_PORT", 8765))


def _plain_connect():
    """A plain connection to the configured database file. No DDL runs here: the schema owner creates the schema."""
    import sqlite3
    from ..store.pipeline import db_path
    con = sqlite3.connect(str(db_path()), timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


connect = _plain_connect


def db():
    """The request's one connection, closed when the request ends."""
    if "con" not in g:
        g.con, g.close_con = connect(), connect is _plain_connect
    return g.con


def _stamp():
    """Changes whenever anything a response depends on may have changed: the database files, config.json or the day."""
    from ..core import config as core_config
    from ..store.pipeline import db_path
    out = [today().isoformat()]
    for f in (str(db_path()), f"{db_path()}-wal", str(core_config.CONFIG)):
        try:
            st = os.stat(f)
            out.append((st.st_mtime_ns, st.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


def _cached_response():
    hit = _responses.get(request.full_path)
    if hit and hit[0] == g.stamp and time.time() - hit[1] < RESPONSE_TTL:
        return app.response_class(hit[2], mimetype="application/json")
    return None


def queue_request():
    """Before a data request computes: answer it from the last identical response, else wait for its turn."""
    if request.method != "GET" or not request.path.startswith("/api/") or request.path in UNQUEUED | SCHEMA_FREE:
        return None
    cache = connect is _plain_connect
    if cache:
        g.stamp = _stamp()
        hit = _cached_response()
        if hit:
            return hit
    _work.acquire()
    g.working = True
    if cache:
        g.stamp = _stamp()
        hit = _cached_response()                  # the request ahead may have been the same one
        if hit:
            return hit
        g.store_response = True
    return None


@app.after_request
def keep_response(resp):
    if g.pop("store_response", False) and resp.status_code == 200 and resp.is_json:
        if len(_responses) > 200:
            _responses.clear()
        _responses[request.full_path] = (g.stamp, time.time(), resp.get_data())
    return resp


@app.teardown_request
def finish(_exc):
    if g.pop("close_con", False):
        g.pop("con").close()
    if g.pop("working", False):
        _work.release()


def schema_version(con):
    return con.execute("PRAGMA user_version").fetchone()[0]


# Endpoints that work before the schema exists.
SCHEMA_FREE = {"/api/health", "/api/setup", "/api/setup/gmail", "/api/setup/identity", "/api/setup/sms/check",
               "/api/setup/profile", "/api/setup/statements", "/api/setup/sync"}


@app.before_request
def guard():
    """Only this machine may talk to the dashboard: the Host header must name the loopback address and our port, which
    also defeats DNS rebinding. No CORS headers are ever sent, so other origins cannot read responses."""
    p = port()
    if request.host not in (f"127.0.0.1:{p}", f"localhost:{p}"):
        return jsonify({"error": "forbidden host"}), 400
    if request.method not in ("GET", "HEAD"):
        # writes: a cross-site page can send a "simple" POST (form or text/plain) without a preflight, so require a JSON
        # body and our own Origin; no CORS headers are ever sent, so nothing else can read or preflight past this
        if request.mimetype != "application/json":
            return jsonify({"error": "Content-Type must be application/json"}), 415
        if request.headers.get("Origin") not in (f"http://127.0.0.1:{p}", f"http://localhost:{p}"):
            return jsonify({"error": "forbidden origin"}), 403
    answered = queue_request()
    if answered is not None:
        return answered
    if request.path.startswith("/api/") and request.path not in SCHEMA_FREE:
        missing = store.missing(db())
        if missing:
            return jsonify({"error": "schema unavailable", "missing": missing,
                            "hint": "run python -m finboard resolve (docs/SCHEMA.md)"}), 503


def _clean(o):
    if isinstance(o, float) and (o != o or o in (float("inf"), float("-inf"))):
        return None
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_clean(v) for v in o]
    if isinstance(o, (dt.date, dt.datetime)):
        return o.isoformat()
    return o


def ok(o):
    return jsonify(_clean(o))


@app.errorhandler(BadRequest)
@app.errorhandler(ValueError)
def bad_request(e):
    return jsonify({"error": str(e)}), 400


def today():
    return dt.date.today()


def cached(key, ttl, fn):
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _lock:
        for k in [k for k, v in _cache.items() if time.time() - v[0] > HISTORY_TTL]:       # keys carry versions: drop old ones
            del _cache[k]
        _cache[key] = (time.time(), val)
    return val


def get_portfolio(con):
    """The valuation engine's snapshot, cached per ledger version (and for at most 30 s, for live prices)."""
    return cached(("portfolio", store.ledger_version(con)), PORTFOLIO_TTL, lambda: portfolio.compute(con, today=today()))


class Ctx:
    """Per-request context: connection, settings, taxonomy and the household switch (include_family=1, RULINGS C18)."""

    def __init__(self):
        self.con = db()
        self.s = load_settings()
        self.tax = Taxonomy(self.s)
        self.t = today()
        self.fam = request.args.get("include_family") in ("1", "true")
        self.closed = request.args.get("include_closed") in ("1", "true")      # show zero-value, closed items

    def rows(self, start=None, end=None):
        return frame.load(self.con, self.tax, start, end, self.fam)

    def accounts(self):
        if connect is not _plain_connect:
            return accounts(self.con, self.t, self.s, self.fam)
        return copy.deepcopy(cached(("accounts", _stamp(), self.fam), PORTFOLIO_TTL, lambda: accounts(self.con, self.t, self.s, self.fam)))

    def streams(self):
        """Recurring streams from the materialised table (C24); computed on the fly only before the first run."""
        led = self.rows(add_months(self.t, -25), self.t)
        rows = store.recurring_streams(self.con)
        if rows:
            return recurring.from_rows(rows, led), True
        return recurring.detect(led, self.s, self.t), False


def arg_list(name, default, allowed=None):
    raw = request.args.get(name)
    vals = [v.strip() for v in raw.split(",") if v.strip()] if raw is not None else list(default)
    if allowed is not None:
        bad = [v for v in vals if v not in allowed]
        if bad:
            raise BadRequest(f"`{name}` accepts {', '.join(allowed)}; got {', '.join(bad)}")
    return vals


def arg_int(name, default, lo, hi):
    try:
        v = int(request.args.get(name, default))
    except ValueError:
        raise BadRequest(f"`{name}` must be an integer")
    return max(lo, min(v, hi))


def period_arg(c):
    first = store.txn_span(c.con)[0]
    a = request.args
    return resolve_period(a.get("period"), a.get("from"), a.get("to"), c.t,
                          dt.date.fromisoformat(first[:10]) if first else None)


TREE_FILTERS = ("account", "account_type", "rail", "group", "category", "merchant", "q", "min", "max")


def tree_filters():
    return frame.clean_filters({k: request.args.get(k) for k in TREE_FILTERS})


def respond(model, data):
    """Validate against the response schema (api/schemas.py) in debug/test mode, then serialise."""
    if app.config.get("VALIDATE_RESPONSES"):
        schemas.validate(model, _clean(data))
    return ok(data)


# ---------------------------------------------------------------- meta
@app.get("/api/health")
def api_health():
    return ok({"ok": True})


@app.get("/api/version")
def api_version():
    """Cheap poll target (RULINGS C4): refetch when `ledger_version` changes. `oldest_feed` is the feed with the worst
    lag relative to its own cadence; a feed that never reported is the oldest (N8)."""
    c = Ctx()
    feeds = store.feed_state(c.con)
    o = store.oldest_feed(feeds)
    return respond("Version", {"ledger_version": store.ledger_version(c.con), "feeds": feeds, "oldest_feed": o,
                               "oldest_feed_at": feeds[o]["at"] if o else None,
                               "generated": dt.datetime.now().isoformat(timespec="seconds")})


@app.get("/api/meta")
def api_meta():
    """Dimensions for filter UIs: taxonomy, rails, accounts, months with completeness, asset classes, settings."""
    c = Ctx()
    span = store.txn_span(c.con)
    months = month_keys(dt.date.fromisoformat(span[0][:10]), c.t) if span[0] else []
    status = cashflow.completeness(c.con, months, c.t, c.fam)
    counts, accts = {}, {}
    for r in c.rows():
        counts[r["month"]] = counts.get(r["month"], 0) + 1
        a = accts.setdefault(r["account_key"], {"key": r["account_key"], "label": r["account"],
                                                "account_type": r["account_type"], "owner": r.get("owner"),
                                                "first": r["ts"][:10], "rows": 0})
        a["last"] = r["ts"][:10]
        a["rows"] += 1
    p = get_portfolio(c.con)
    return respond("Meta", {
        "today": c.t.isoformat(), "taxonomy": c.tax.describe(),
        "rails": [{"key": k, "label": v} for k, v in RAIL_LABELS.items()],
        "kinds": ["spend", "income", "refund", "received_back", "family_in", "investment", "redemption", "card_payment", "transfer"],
        "accounts": sorted(accts.values(), key=lambda a: (a["account_type"], a["label"])),
        "months": [{"month": m, "rows": counts.get(m, 0), **status[m]} for m in months],
        "asset_classes": [x["class"] for x in p["classes"]],
        "platforms": sorted({(x["platform_key"] or x["platform"], x["platform"])
                             for h in p["holdings"] for x in h.get("positions") or [h]}),
        "periods": ["this_month", "last_month", "3m", "6m", "12m", "24m", "ytd", "fy", "last_fy", "all", "YYYY-MM", "YYYY", "FYyy-yy"],
        "settings": {k: c.s[k] for k in ("essential_groups", "emergency_fund_months", "burn_months", "rebalance_band",
                                         "card_due_days", "target_allocation", "monthly_budget")}})


# ---------------------------------------------------------------- overview
@app.get("/api/overview")
def api_overview():
    """Default landing summary: net worth, headline metrics with formulas, this month, movers, attention."""
    c = Ctx()
    start = add_months(c.t.replace(day=1), -13)
    rows = c.rows(start, c.t)
    series = cashflow.monthly(c.con, rows, c.s, start, c.t, c.t, c.fam)
    p = get_portfolio(c.con)
    accts = c.accounts()
    streams, _ = c.streams()
    per = period_arg(c)
    per_rows = [r for r in rows if per.contains(r["ts"])] if per.start >= start else c.rows(per.start, per.end)
    metrics = summary.headline(series, p, accts, c.s, recurring.summary(streams), per_rows, c.t)
    alloc = investments.allocation(p, c.s)
    liab = liabilities(c.con, c.s, streams, c.t, c.fam)
    sip = investments.sips(c.con, c.t)
    past = store.networth_daily(c.con, (c.t - dt.timedelta(days=30)).isoformat())
    m30 = past[0] if past else None
    return respond("Overview", {
        "asof": p["asof"], "period": per.to_json(),
        "net_worth": {"value": p["net_worth"], "investments": p["investments"], "cash": p["cash"],
                      "card_outstanding": p["card_due"], "invested": p["invested"], "gain": p["gain"], "xirr": p["xirr"],
                      "day_change": p["day_change"],
                      "investments_30d_ago": m30["invested_value_p"] / 100 if m30 else None,
                      "investments_change_30d": (p["investments"] - m30["invested_value_p"] / 100) if m30 else None,
                      "contributions_30d": (p["invested"] - m30["cost_p"] / 100) if m30 else None},
        "metrics": metrics,
        "this_month": summary.this_month(series, c.t),
        "series": series[-13:],
        "allocation": [{k: r[k] for k in ("class", "value", "pct", "target", "drift")} for r in alloc["rows"]],
        "movers": summary.movers(rows, c.t),
        "upcoming": recurring.upcoming(streams, c.t, 14),
        "attention": (summary.setup(store.feed_state(c.con), [d["kind"] for d in store.health(c.con)["documents"]])
                      if first_run(c) else
                      summary.attention(p, alloc, liab, sip, streams, series, summary.unusual(rows, c.t), metrics, accts, c.t, rows)),
        "insights": p["insights"],
    })


# ---------------------------------------------------------------- net worth
@app.get("/api/networth")
def api_networth():
    c = Ctx()
    p = get_portfolio(c.con)
    return respond("NetworthTree", investments.networth_tree(c.con, p, c.accounts(), c.s, history_points(c), c.t, c.closed))


def history_points(c, since="0000", step="week"):
    """Points from the materialised networth_daily (C24), sampled by `step` (day | week | month)."""
    rows = store.networth_daily(c.con, since)
    out = []
    for i, r in enumerate(rows):
        d = dt.date.fromisoformat(r["date"])
        last = i == len(rows) - 1
        if not last and ((step == "week" and d.weekday() != 6) or
                         (step == "month" and (d + dt.timedelta(days=1)).day != 1)):
            continue
        out.append({"date": r["date"], "value": r["invested_value_p"] / 100, "invested": r["cost_p"] / 100,
                    "gain": (r["invested_value_p"] - r["cost_p"]) / 100,
                    "classes": {k: v / 100 for k, v in r["by_class"].items()},
                    "cash": None if r["cash_p"] is None else r["cash_p"] / 100,
                    "card_outstanding": None if r["card_outstanding_p"] is None else r["card_outstanding_p"] / 100,
                    "net_worth": None if r["total_p"] is None else r["total_p"] / 100})
    return out


@app.get("/api/networth/history")
def api_networth_history():
    """Investment value vs FIFO cost over time, per class, with cash and net worth where known (materialised daily)."""
    c = Ctx()
    step = request.args.get("step", "week")
    if step not in ("day", "week", "month"):
        raise BadRequest("`step` accepts day, week, month")
    pts = history_points(c, request.args.get("from") or "0000", step)
    return respond("NetworthHistory", {"points": pts, "step": step, "materialized": bool(pts),
                                       "classes": sorted({k for h in pts for k in h["classes"]})})



@app.get("/api/networth/yearly")
def api_networth_yearly():
    """Investments year by year: start value, money added, growth and end value per calendar or financial year."""
    c = Ctx()
    basis = request.args.get("basis", "calendar")
    if basis not in ("calendar", "fy"):
        raise BadRequest("`basis` accepts calendar, fy")
    return respond("Yearly", yearly.compute(c.con, basis))


@app.get("/api/networth/moves")
def api_networth_moves():
    """What moved net worth since the last daily snapshot: market, new trades, back-dated imports, cash, other."""
    c = Ctx()
    return respond("Moves", moves.compute(c.con, get_portfolio(c.con), c.t))

# ---------------------------------------------------------------- cash flow
@app.get("/api/cashflow")
def api_cashflow():
    """Monthly income / spend / savings / investing for the period, totals, comparison and an optional split."""
    c = Ctx()
    per = period_arg(c)
    f = tree_filters()
    rows = frame.apply(c.rows(per.start, per.end), f)
    series = cashflow.monthly(c.con, rows, c.s, per.start, per.end, c.t, c.fam)
    out = {"period": per.to_json(), "filters": f, "series": series, "totals": cashflow.window_totals(series),
           "compare": None, "split": None,
           "note": "invested/redeemed come from the trade ledger and ignore transaction filters" if f else None}
    cmp_mode = request.args.get("compare")
    if cmp_mode:
        if cmp_mode not in ("prev", "yoy"):
            raise BadRequest("`compare` accepts prev or yoy")
        cp = per.compare(cmp_mode)
        crow = frame.apply(c.rows(cp.start, cp.end), f)
        out["compare"] = {"mode": cmp_mode, "period": cp.to_json(),
                          "totals": cashflow.window_totals(cashflow.monthly(c.con, crow, c.s, cp.start, cp.end, c.t, c.fam))}
    by = request.args.get("split")
    if by:
        if by not in ("group", "category", "rail", "account", "merchant"):
            raise BadRequest("`split` accepts group, category, rail, account, merchant")
        out["split"] = {"by": by, **cashflow.split(rows, by, per.start, per.end, top=arg_int("top", 8, 1, 30))}
    return respond("Cashflow", out)


def _tree(value_fn, default_levels):
    c = Ctx()
    per = period_arg(c)
    f = tree_filters()
    levels = arg_list("levels", default_levels, hierarchy.ALLOWED_LEVELS)
    if not levels or len(set(levels)) != len(levels):
        raise BadRequest("`levels` must list distinct dimensions")
    modes = arg_list("compare", ["prev"], ("prev", "yoy", "avg", "none"))
    rows = frame.apply(c.rows(per.start, per.end), f)
    compare, info = {}, {}
    for m in modes:
        if m in ("prev", "yoy"):
            cp = per.compare(m)
            compare[m] = (frame.apply(c.rows(cp.start, cp.end), f), 1.0)
            info[m] = {**cp.to_json(), "months": None}
        elif m == "avg":
            a0, a1 = add_months(per.start.replace(day=1), -6), per.start - dt.timedelta(days=1)
            st = cashflow.completeness(c.con, month_keys(a0, a1), c.t, c.fam)
            good = [k for k, v in st.items() if v["status"] == "complete"]
            if good:
                base = [r for r in c.rows(a0, a1) if r["month"] in good]
                compare["avg"] = (frame.apply(base, f), hierarchy.month_equiv(per) / len(good))
            info["avg"] = {"months": good, "label": f"average of {len(good)} complete months before the period"}
    budget = None
    if value_fn is hierarchy.spend_value and c.s["monthly_budget"]:
        me = hierarchy.month_equiv(per)
        keys = {r["category"]: r["category_key"] for r in rows}
        budget = {("category", keys[k]): v * me for k, v in c.s["monthly_budget"].items() if k in keys}
    tree = hierarchy.build(rows, levels, value_fn, base_filters={**f, "from": per.start.isoformat(), "to": per.end.isoformat()},
                           compare=compare, top=arg_int("top", 8, 1, 100), budget=budget)
    return respond("Tree", {"period": per.to_json(), "levels": levels, "filters": f, "compare": info, "tree": tree})


@app.get("/api/spending")
def api_spending():
    return _tree(hierarchy.spend_value, hierarchy.SPEND_LEVELS)


@app.get("/api/income")
def api_income():
    return _tree(hierarchy.income_value, hierarchy.INCOME_LEVELS)


@app.get("/api/txns")
def api_txns():
    """Ledger list with filters, totals and cross-filter facets (every drill-down lands here)."""
    c = Ctx()
    a = request.args
    return respond("TxnList", frame.query(c.con, {k: a.get(k) for k in frame.FILTERS}, limit=a.get("limit", 100),
                                          offset=a.get("offset", 0), sort=a.get("sort", "ts"), desc=a.get("dir", "desc") != "asc",
                                          facets=a.get("facets", "1") != "0", tax=c.tax, include_family=c.fam))


@app.get("/api/txns/<int:txn_id>")
def api_txn(txn_id):
    """One ledger row with the sources behind it ("how was this computed")."""
    c = Ctx()
    raw = store.ledger_row(c.con, txn_id)
    if not raw:
        return jsonify({"error": "not found"}), 404
    row = next(r for r in frame.load(c.con, c.tax, raw["ts"][:10], raw["ts"][:10], include_family=True) if r["id"] == txn_id)
    return respond("TxnDetail", {"txn": frame.public(row), "sources": store.provenance(c.con, "txn", txn_id)})


# ---------------------------------------------------------------- investments
@app.get("/api/investments")
def api_investments():
    c = Ctx()
    return respond("Returns", investments.returns(c.con, get_portfolio(c.con), request.args.get("group_by", "class"), c.t, c.closed))


@app.get("/api/investments/holding")
def api_holding():
    c = Ctx()
    key = request.args.get("instrument")
    if not key:
        raise BadRequest("`instrument` (instrument key) is required")
    h = investments.holding(c.con, get_portfolio(c.con), key, c.t)
    if not h:
        return jsonify({"error": "not found"}), 404
    return respond("Holding", h)


@app.get("/api/investments/contributions")
def api_contributions():
    c = Ctx()
    per = period_arg(c)
    series = {r["date"]: r for r in store.networth_daily(c.con, add_months(per.start, -1).isoformat())}
    return respond("Contributions", {"period": per.to_json(), "materialized": bool(series),
                                     **investments.contributions(c.con, get_portfolio(c.con), per.start, per.end, c.t, series or None)})


@app.get("/api/investments/sips")
def api_sips():
    c = Ctx()
    return respond("Sips", investments.sips(c.con, c.t))


@app.get("/api/investments/allocation")
def api_allocation():
    c = Ctx()
    return respond("Allocation", investments.allocation(get_portfolio(c.con), c.s))


@app.get("/api/investments/tax")
def api_tax():
    c = Ctx()
    return respond("Tax", investments.tax(get_portfolio(c.con), c.t))


@app.get("/api/investments/benchmark")
def api_benchmark():
    """Each market-priced class against the same money, on the same dates, in one index fund (analytics/benchmark.py)."""
    b = get_portfolio(Ctx().con)["benchmark"]
    return respond("Benchmark", {"available": True, **b} if b else {"available": False})


# ---------------------------------------------------------------- recurring, accounts, liabilities, review
def first_run(c):
    """No ledger rows and no trades yet: a fresh install."""
    return store.txn_span(c.con)[2] == 0 and not store.trades(c.con, limit=1, include_family=True)


@app.get("/api/goals/fire")
def api_goal_fire():
    """FIRE goal from config analytics.goals.fire. Without one: {"configured": false, "setup": {...}} with the config
    snippet to add (200, so an unconfigured goal is not an error). Formulas: analytics/goals.py."""
    c = Ctx()
    start = add_months(c.t.replace(day=1), -13)
    series = cashflow.monthly(c.con, c.rows(start, c.t), c.s, start, c.t, c.t, c.fam)
    g = goals.fire(get_portfolio(c.con), c.accounts(), series, (c.s.get("goals") or {}).get("fire"), c.t)
    if g is None:
        return respond("FireGoalSetup", {"configured": False, "setup": {
            "config_path": "analytics.goals.fire",
            "snippet": {"analytics": {"goals": {"fire": {"monthly_passive_income": 100000}}}},
            "explanation": "Add the monthly passive income you want, in today's rupees, to config.json. Optional: swr, "
                           "inflation, real_return, exclude_classes, include_locked, target_year (or birth_year + target_age)."}})
    return respond("FireGoal", {"configured": True, **g})


@app.post("/api/rules/category")
def api_rule_category():
    """Add a category rule to config.json (see api/rules.py); the resolve that applies it runs asynchronously."""
    body = request.get_json(silent=True)
    try:
        out = rules.add_category_rule(db(), body)
    except rules.RuleError as e:
        return jsonify({"error": str(e)}), 400
    _cache.clear()
    _responses.clear()
    return respond("RuleResult", out)


# ---------------------------------------------------------------- first-run setup (api/setup.py)
def setup_connect():
    """The setup wizard runs before any job has created the database: open it through the store, which creates the
    schema when missing."""
    con = db()
    if store.missing(con):
        from ..store.pipeline import connect as store_connect, db_path
        con = store_connect(db_path())
    return con


def _setup_call(fn, model):
    try:
        out = fn(setup_connect(), request.get_json(silent=True))
    except setup.RateLimited as e:
        return jsonify({"error": str(e)}), 429
    except setup.SetupError as e:
        return jsonify({"error": str(e)}), 400
    _cache.clear()
    _responses.clear()
    return respond(model, out)


@app.get("/api/setup")
def api_setup():
    return respond("SetupState", setup.setup_state(setup_connect()))


@app.post("/api/setup/gmail")
def api_setup_gmail():
    return _setup_call(setup.connect_gmail, "SetupGmailResult")


@app.post("/api/setup/identity")
def api_setup_identity():
    return _setup_call(setup.store_identity, "SetupIdentityResult")


@app.post("/api/setup/sms/check")
def api_setup_sms():
    return respond("SmsState", setup.sms_state(setup_connect()))


@app.post("/api/setup/profile")
def api_setup_profile():
    return _setup_call(setup.save_profile, "SetupOk")


@app.post("/api/setup/statements")
def api_setup_statements():
    return _setup_call(setup.mark_statement, "SetupOk")


@app.post("/api/setup/sync")
def api_setup_sync():
    from ..store.pipeline import db_path
    return _setup_call(lambda con, body: setup.start_sync(con, db_path()), "SetupOk")


@app.get("/api/recurring")
def api_recurring():
    c = Ctx()
    streams, materialized = c.streams()
    st = request.args.get("status")
    if st:
        if st not in ("active", "late", "stopped"):
            raise BadRequest("`status` accepts active, late, stopped")
        streams = [x for x in streams if x["status"] == st]
    return respond("Recurring", {"streams": streams, "summary": recurring.summary(streams), "materialized": materialized,
                                 "upcoming": recurring.upcoming(streams, c.t, arg_int("days", 35, 1, 120))})


@app.get("/api/accounts")
def api_accounts():
    c = Ctx()
    accts = c.accounts()
    shown = accts if c.closed else [a for a in accts if not investments.is_closed(a["balance"])]
    return respond("Accounts", {"accounts": shown, "hidden_closed": len(accts) - len(shown), "totals": {
        "cash": sum(a["balance"] for a in accts if a["account_type"] == "bank"),
        "cash_stale": sum(a["balance"] for a in accts if a["account_type"] == "bank" and a["stale"]),
        "card_outstanding": sum(a["balance"] for a in accts if a["account_type"] == "card"),
        "stale_accounts": sum(1 for a in accts if a["stale"])}})


@app.get("/api/liabilities")
def api_liabilities():
    c = Ctx()
    streams, _ = c.streams()
    return respond("Liabilities", liabilities(c.con, c.s, streams, c.t, c.fam, c.closed))


@app.get("/api/review/uncategorised")
def api_review():
    c = Ctx()
    per = period_arg(c)
    return respond("Review", {"period": per.to_json(), **summary.uncategorised(c.rows(per.start, per.end), arg_int("top", 25, 1, 200))})


def private_words():
    """Names in config.json (self patterns, payee rules, investors) that the masked views of messages hide."""
    from ..core.config import load_config
    from ..core.redact import config_words
    try:
        return config_words(load_config())
    except (SystemExit, OSError, ValueError):
        return set()


@app.get("/api/system")
def api_system():
    """Data health: jobs, unparsed, sender coverage, documents, link coverage, kind violations, reconciliation,
    verify results, month coverage per account, freshness."""
    c = Ctx()
    span = store.txn_span(c.con)
    keys = month_keys(add_months(c.t.replace(day=1), -23), c.t)
    status = cashflow.completeness(c.con, keys, c.t, c.fam)
    return respond("System", {**store.health(c.con, private_words()), "reconciliation": [{**r, "ok": bool(r["ok"])} for r in store.reconciliation(c.con)],
                              "verify": store.read_state_json(c.con, "verify"),
                              "months": [{"month": k, **status[k]} for k in keys],
                              "feeds": store.feed_state(c.con), "latest_price_date": store.latest_price_date(c.con),
                              "sms_cursor_reset": store.cursor_reset(c.con),
                              "ledger": {"first": span[0], "last": span[1], "rows": span[2],
                                         "version": store.ledger_version(c.con)},
                              "generated": dt.datetime.now().isoformat(timespec="seconds")})


UNBUILT = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>finboard: UI not built</title>
<meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="font:16px/1.5 system-ui,sans-serif;max-width:40rem;margin:4rem auto;padding:0 1rem">
<h1>UI not built</h1><p>The API is running, but there is no UI build.</p>
<p>Run <code>cd frontend &amp;&amp; npm run build</code>, then reload.</p></body></html>"""


def _web():
    """The UI build (frontend/dist), or None when it isn't built."""
    return DIST if (DIST / "index.html").exists() else None


def _unbuilt():
    resp = app.response_class(UNBUILT, status=503, mimetype="text/html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/")
def index():
    web = _web()
    if web is None:
        return _unbuilt()
    resp = send_from_directory(web, "index.html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/<path:p>")
def static_files(p):
    web = _web()
    if p.startswith("api/"):
        return jsonify({"error": "not found"}), 404
    if web is None:
        return _unbuilt()
    if (web / p).is_file():
        resp = send_from_directory(web, p)
        if p.startswith("assets/"):      # content-hashed by Vite: safe to cache forever
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp
    return index()                       # client-side route


def warm():
    """Compute what every page needs once at start, so the first visit after a restart doesn't wait for it."""
    c = app.test_client()
    for path in ("overview", "accounts", "liabilities", "meta", "system"):
        try:
            c.get(f"/api/{path}", base_url=f"http://127.0.0.1:{port()}")
        except Exception as e:                      # a broken page reports itself when it is opened
            print(f"warm-up {path}: {type(e).__name__}: {e}", flush=True)


def main():
    threading.Thread(target=warm, daemon=True).start()
    app.run(host="127.0.0.1", port=port(), debug=False, threaded=True)


if __name__ == "__main__":
    main()
