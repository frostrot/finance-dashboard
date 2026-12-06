"""Local dashboard server: http://127.0.0.1:8765  (bound to localhost only)."""
from ..core.config import load_config
import datetime as dt
import json
from .. import pipeline
import threading
import time

from flask import Flask, jsonify, request, send_from_directory

from ..analytics import cashflow

from ..analytics import portfolio, sense
from ..core.config import DATA
from ..core.db import ROOT, connect, get_state

app = Flask(__name__, static_folder=None)


def _count_files(folder):
    """Documents the pipeline could not open (wrong password or unknown layout) sit here until fixed."""
    try:
        return sum(1 for p in folder.iterdir() if p.is_file() and not p.name.endswith(".meta.json"))
    except OSError:
        return 0


def _expected_accounts(con):
    """Your own savings accounts from config "primary_accounts", with the date of the latest transaction seen for each,
    so the dashboard can say 'no data at all from this account' rather than silently omitting it."""
    c = load_config()
    names = c.get("accounts", {}).get("names", {})
    out = []
    for bank, last4 in c.get("primary_accounts", {}).items():
        if bank.startswith("_") or not last4:
            continue
        label = names.get(last4) or f"{bank} Bank xx{last4}"
        r = con.execute("SELECT MAX(ts) t, COUNT(*) n FROM txns WHERE account=? OR account=?", (label, f"{bank} Bank xx{last4}")).fetchone()
        out.append({"bank": bank, "last4": last4, "label": label, "last_ts": r["t"], "txns": r["n"]})
    return out
WEB = ROOT / "frontend"
_cache = {"t": 0, "data": None, "hist": None, "hist_t": 0}
_lock = threading.Lock()


def _clean(o):
    if isinstance(o, float) and (o != o or o in (float("inf"), float("-inf"))):
        return None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_clean(v) for v in o]
    if isinstance(o, (dt.date, dt.datetime)):
        return o.isoformat()
    return o


def build():
    con = connect()
    p = portfolio.compute(con)
    cf = cashflow.compute(con)
    now = time.time()
    if _cache["hist"] is None or now - _cache["hist_t"] > 1800:
        _cache["hist"] = portfolio.history(con, step_days=7)
        _cache["hist_t"] = now
    hist = list(_cache["hist"])
    if hist:   # make the last point live
        hist[-1] = {**hist[-1], "date": dt.date.today().isoformat(), "value": p["investments"], "invested": p["invested"],
                    "classes": {c["class"]: c["value"] for c in p["classes"]}}
    runs = [dict(r) for r in con.execute(
        "SELECT job, MAX(finished) finished, ok FROM runs r WHERE id IN (SELECT MAX(id) FROM runs GROUP BY job) GROUP BY job")]
    fails = [dict(r) for r in con.execute(
        "SELECT job, finished, substr(detail,1,600) detail FROM runs WHERE ok=0 ORDER BY id DESC LIMIT 5")]
    unparsed = [dict(r) for r in con.execute("SELECT received, sender, subject, snippet FROM unparsed ORDER BY received DESC LIMIT 40")]
    recon = json.loads(get_state(con, "reconciliation", "null") or "null")
    price_age = con.execute("SELECT MAX(date) d FROM prices").fetchone()["d"]
    health = {
        "runs": runs, "failures": fails, "unparsed": unparsed,
        "unparsed_count": con.execute("SELECT COUNT(*) n FROM unparsed").fetchone()["n"],
        "gmail_last_sync": get_state(con, "gmail_last_sync"), "gmail_configured": bool(load_config()["gmail"].get("user")),
        "reconciliation": recon, "latest_price_date": price_age,
        "trade_sources": [dict(r) for r in con.execute("SELECT source, COUNT(*) n, MAX(date) last FROM trades GROUP BY source")],
        "coverage": pipeline.coverage(con), "documents": pipeline.documents(con),
        "failed_documents": _count_files(DATA / "failed"),
        "sms_messages": con.execute("SELECT COUNT(*) n FROM raw_messages WHERE channel='sms'").fetchone()["n"],
        "expected_accounts": _expected_accounts(con),
    }
    try:
        checks, flows = sense.run(con, cf, p, health), sense.monthly_flows(con)
    except Exception as e:                      # a broken check must never take the dashboard down
        checks, flows = [{"id": "sense_failed", "level": "info", "tab": "health", "title": "Sense checks could not run", "why": str(e)[:200]}], []
    return _clean({"portfolio": p, "cashflow": cf, "history": hist, "health": health, "sense": checks, "flows": flows,
                   "generated": dt.datetime.now().isoformat(timespec="seconds")})


@app.after_request
def cors(resp):
    """Allow a separately served frontend on localhost (e.g. `python -m http.server` in frontend/)."""
    origin = request.headers.get("Origin", "")
    if origin.startswith(("http://127.0.0.1", "http://localhost")):
        resp.headers["Access-Control-Allow-Origin"] = origin
    return resp


@app.get("/api/health")
def api_health():
    return jsonify({"ok": True})


@app.get("/api/all")
def api_all():
    with _lock:
        if _cache["data"] is None or time.time() - _cache["t"] > 30:
            _cache["data"] = build()
            _cache["t"] = time.time()
        return jsonify(_cache["data"])


@app.get("/")
def index():
    return send_from_directory(WEB, "index.html")


@app.get("/<path:p>")
def static_files(p):
    return send_from_directory(WEB, p)


def main():
    import os; app.run(host="127.0.0.1", port=int(os.environ.get("FIN_PORT", 8765)), debug=False, threaded=True)


if __name__ == "__main__":
    main()
