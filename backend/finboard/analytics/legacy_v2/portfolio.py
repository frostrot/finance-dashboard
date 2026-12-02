"""Portfolio maths: FIFO lots, holdings, XIRR, real historical net worth, capital-gains estimate."""
from ...core import parsers
from ...core.parsers import broker_name
from ...core.config import load_config
import bisect
import datetime as dt
import json
from collections import defaultdict

from ...core.db import ROOT, connect

D = dt.date.fromisoformat


def cfg():
    return load_config()


# ---------------------------------------------------------------- XIRR
def xirr(flows):
    """flows: [(date, amount)] with investments negative. Newton with bisection fallback."""
    flows = [(d, a) for d, a in flows if abs(a) > 1e-9]
    if len(flows) < 2 or not any(a < 0 for _, a in flows) or not any(a > 0 for _, a in flows):
        return None
    t0 = min(d for d, _ in flows)
    ts = [((d - t0).days / 365.0, a) for d, a in flows]

    def npv(r):
        return sum(a / (1 + r) ** t for t, a in ts)

    # NPV can change sign more than once (mixed buy/sell histories): find every bracket on a grid and solve the one
    # closest to a realistic return, instead of giving up when the outer ends share a sign
    grid = [-0.99, -0.9, -0.75, -0.5, -0.3, -0.2, -0.1, 0.0, 0.05, 0.1, 0.15, 0.2, 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10]
    vals = []
    for g in grid:
        try:
            vals.append(npv(g))
        except (OverflowError, ZeroDivisionError):
            vals.append(None)
    brackets = [(grid[i], grid[i + 1]) for i in range(len(grid) - 1)
                if vals[i] is not None and vals[i + 1] is not None and vals[i] * vals[i + 1] <= 0]
    if not brackets:
        return None
    lo, hi = min(brackets, key=lambda b: abs((b[0] + b[1]) / 2 - 0.1))
    for _ in range(200):
        mid = (lo + hi) / 2
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-7:
            break
    return (lo + hi) / 2


# ---------------------------------------------------------------- tax rules (India, post 23-Jul-2024)
def tax_rule(asset, cls):
    """(long-term threshold in days, LTCG rate, STCG rate or 'slab', exempt-pool eligible)."""
    n = asset.lower()
    if cls == "Crypto":
        return (None, 0.30, 0.30, False)            # VDA: flat 30%, no LT concept
    if cls in ("PPF", "NPS", "EPF"):
        return (None, 0.0, 0.0, False)              # EEE / locked till retirement
    if cls == "P2P Lending":
        return (None, "slab", "slab", False)        # interest taxed at slab
    if cls == "Gold":
        return (None, 0.0, 0.0, False)              # SGB held to maturity: tax-free
    if cls == "Mutual Funds" and ("overnight" in n or "liquid" in n):
        return (None, "slab", "slab", False)        # debt bought after Apr-2023: slab
    if cls == "Mutual Funds" and ("gold" in n or "silver" in n):
        return (730, 0.125, "slab", False)          # non-equity FoF
    if cls in ("US Stocks", "Unlisted"):
        return (730, 0.125, "slab", False)
    return (365, 0.125, 0.20, True)                 # listed equity & equity MFs


# ---------------------------------------------------------------- ledger replay
class Lot:
    __slots__ = ("date", "units", "cost")

    def __init__(self, date, units, cost):
        self.date, self.units, self.cost = date, units, cost


def replay(trades):
    """Replay trades per asset with FIFO. Returns open lots, realized gains, split factors and cash flows."""
    lots = defaultdict(list)
    realized = []                       # (sell_date, asset, cls, buy_date, units, cost, proceeds)
    splits = defaultdict(list)          # asset -> [(date, factor)]
    flows = defaultdict(list)           # asset -> [(date, amount)]
    ppf_interest = []                   # (date, amount)
    deficit = defaultdict(float)        # units sold with no matching buy yet
    deficit_px = {}
    cls_of = {}
    for t in trades:
        a, cls, typ, d = t["asset"], t["asset_class"], t["type"], D(t["date"])
        u, amt = t["units"], t["amount"]
        cls_of[a] = cls
        held = sum(l.units for l in lots[a])
        if typ in ("Buy", "SIP"):
            flows[a].append((d, -amt))
            if deficit[a] > 1e-9 and u > 0:
                # closes an earlier sell that had no recorded buy (gap in the source log)
                take = min(deficit[a], u)
                sd, spx = deficit_px[a]
                realized.append((sd, a, cls, d, take, amt * take / u, take * spx))
                deficit[a] -= take
                amt -= amt * take / u
                u -= take
            if u > 1e-9:
                lots[a].append(Lot(d, u, amt))
        elif typ == "Split":
            # sheet logs a split as "extra units"; convert to a ratio and scale existing lots (cost kept)
            if held > 0:
                f = (held + u) / held
                for l in lots[a]:
                    l.units *= f
                splits[a].append((d, f))
        elif typ == "Bonus":
            if held > 0:
                splits[a].append((d, (held + u) / held))   # price feeds adjust bonus like a split
            lots[a].append(Lot(d, u, 0.0))                # tax: bonus acquired on allotment at nil cost
        elif typ == "Interest":
            if cls == "PPF":
                ppf_interest.append((d, amt))
                lots[a].append(Lot(d, 0.0, 0.0))
        elif typ == "Sell":
            flows[a].append((d, amt))
            rem = u
            px = amt / u if u else 0
            while rem > 1e-9 and lots[a]:
                l = lots[a][0]
                take = min(l.units, rem)
                cost = l.cost * (take / l.units) if l.units else 0
                realized.append((d, a, cls, l.date, take, cost, take * px))
                l.units -= take
                l.cost -= cost
                rem -= take
                if l.units <= 1e-9:
                    lots[a].pop(0)
            if rem > 1e-9:
                deficit[a] += rem
                deficit_px[a] = (d, px)
    return lots, realized, splits, flows, ppf_interest, cls_of


def load_trades(con):
    # same-day buys before sells, so intraday (sell-logged-first) trades net out correctly
    return [dict(r) for r in con.execute(
        "SELECT * FROM trades ORDER BY date, CASE type WHEN 'Sell' THEN 1 ELSE 0 END, id")]


class PriceBook:
    def __init__(self, con):
        self.series = defaultdict(list)
        for r in con.execute("SELECT asset, date, price FROM prices ORDER BY asset, date"):
            self.series[r["asset"]].append((r["date"], r["price"]))
        self.dates = {a: [d for d, _ in s] for a, s in self.series.items()}

    def on(self, asset, date):
        ds = self.dates.get(asset)
        if not ds:
            return None
        i = bisect.bisect_right(ds, date) - 1
        return self.series[asset][i][1] if i >= 0 else None

    def latest(self, asset):
        s = self.series.get(asset)
        return (s[-1][1], s[-1][0]) if s else (None, None)


def ppf_value(trades_ppf, interest, asof, rate):
    """Contributions + credited interest + accrued (not yet credited) interest for the current FY."""
    contrib = sum(t["amount"] for t in trades_ppf if t["type"] == "Buy" and D(t["date"]) <= asof)
    credited = sum(a for d, a in interest if d <= asof)
    fy_start = dt.date(asof.year if asof.month >= 4 else asof.year - 1, 4, 1)
    bal_at_fy = sum(t["amount"] for t in trades_ppf if t["type"] == "Buy" and D(t["date"]) < fy_start) + \
        sum(a for d, a in interest if d < fy_start)
    months = (asof.year - fy_start.year) * 12 + asof.month - fy_start.month
    accrued = bal_at_fy * rate * months / 12
    for t in trades_ppf:
        d = D(t["date"])
        if t["type"] == "Buy" and fy_start <= d <= asof:
            accrued += t["amount"] * rate * max(0, (asof - d).days) / 365
    return contrib + credited + accrued, contrib


# ---------------------------------------------------------------- main computation
def compute(con=None):
    con = con or connect()
    c = cfg()
    trades = load_trades(con)
    lots, realized, splits, flows, ppf_int, cls_of = replay(trades)
    pb = PriceBook(con)
    today = dt.date.today()
    plat_cfg, plat_default = c.get("platforms", {}), c.get("default_platform", {})
    plat_trade = {}
    for t in trades:
        if t["platform"] and t["platform"] not in ("AMC SMS", "RTA", "KFintech", "KFintech statement") and not t["platform"].startswith("KFintech ("):
            plat_trade[t["asset"]] = t["platform"]
    plat_trade.update({k: v for k, v in plat_cfg.items() if not k.startswith("_")})      # explicit config beats trade history
    rec = con.execute("SELECT v FROM state WHERE k='reconciliation'").fetchone()
    for r in (json.loads(rec["v"])["rows"] if rec else []):          # the depository statement says where it is held
        b = r.get("broker") or broker_name(r["source"])
        if b:
            plat_trade[r["asset"]] = parsers.MF_PLATFORM.get(b, b) if r["source"].lower().endswith("demat") else b

    holdings = []
    ppf_trades = [t for t in trades if t["asset_class"] == "PPF"]
    for a, ls in lots.items():
        cls = cls_of[a]
        units = sum(l.units for l in ls)
        cost = sum(l.cost for l in ls)
        if cls == "PPF":
            if not ppf_trades:
                continue
            value, contrib = ppf_value(ppf_trades, ppf_int, today, c.get("ppf_rate", 0.071))
            stmt = con.execute("SELECT v FROM state WHERE k='ppf_statement'").fetchone()
            if stmt:          # bank statement is truth: balance + deposits since + interest accrued since
                st = json.loads(stmt["v"])
                rate = c.get("ppf_rate", 0.071)
                after = [t for t in ppf_trades if t["type"] == "Buy" and t["date"] > st["date"]]
                days = (today - D(st["date"])).days
                value = st["value"] * (1 + rate * days / 365) + sum(t["amount"] * (1 + rate * (today - D(t["date"])).days / 365) for t in after)
                contrib = max(contrib, sum(t["amount"] for t in ppf_trades if t["type"] == "Buy"))
            px, pdate, units, cost = None, today.isoformat(), 1, contrib
        elif a == "MF flows awaiting statement":
            net = sum(t["amount"] if t["type"] == "Buy" else -t["amount"] for t in trades if t["asset"] == a)
            if abs(net) < 1:
                continue
            value, cost, px, pdate, units = net, net, None, today.isoformat(), 1
        elif cls == "EPF":         # latest authoritative balance (passbook closing or SMS update) + interest since + estimates + accrual
            cost = sum(l.cost for l in ls)
            # the active member ID = the one with the most recent contribution (closed IDs report 0 after transfer)
            act = con.execute("""SELECT member FROM (SELECT member, date FROM epf_passbook WHERE kind='contribution'
                                 UNION ALL SELECT member, date FROM epf WHERE member<>'(all)' AND contribution IS NOT NULL)
                                 ORDER BY date DESC LIMIT 1""").fetchone() if con.execute(
                "SELECT 1 FROM sqlite_master WHERE name='epf_passbook'").fetchone() else \
                con.execute("SELECT member FROM epf WHERE member<>'(all)' ORDER BY date DESC LIMIT 1").fetchone()
            last = con.execute("SELECT date, balance FROM epf WHERE member=? AND balance IS NOT NULL ORDER BY date DESC LIMIT 1",
                               (act["member"] if act else "",)).fetchone()
            value, pdate = (last["balance"], last["date"]) if last else (cost, today.isoformat())
            if last:
                value += con.execute("SELECT COALESCE(SUM(interest),0) FROM epf WHERE member='(all)' AND date>?", (last["date"],)).fetchone()[0] \
                    if not con.execute("SELECT 1 FROM epf WHERE month='passbook-closing' AND date=?", (last["date"],)).fetchone() else 0
                value += sum(t["amount"] for t in trades if t["asset"] == a and t["date"] > last["date"] and ":est:" in (t["source_ref"] or ""))
                rate = c.get("epf_rate", 0.0825)
                fy0 = dt.date(today.year if today.month >= 4 else today.year - 1, 4, 1)
                opening = con.execute("SELECT balance FROM epf WHERE month='passbook-opening' AND date=? ORDER BY balance DESC LIMIT 1",
                                      ((fy0 - dt.timedelta(days=1)).isoformat(),)).fetchone()
                opening = opening["balance"] if opening else (con.execute("SELECT balance FROM epf WHERE member='(all)' ORDER BY date DESC LIMIT 1").fetchone() or {"balance": 0})["balance"]
                value += opening * rate * (today - fy0).days / 365
                value += sum(t["amount"] * rate * max(0, (today - D(t["date"])).days) / 365
                             for t in trades if t["asset"] == a and t["type"] == "Buy" and t["date"] >= fy0.isoformat())
            px, units = None, 1
        elif cls == "NPS":
            val = con.execute("SELECT v FROM state WHERE k='nps_valuation'").fetchone()
            cost = sum(l.cost for l in ls)
            value = cost
            pdate = today.isoformat()
            if val:           # official Protean valuation + contributions since (at cost)
                v = json.loads(val["v"])
                value = v["value"] + sum(t["amount"] for t in trades if t["asset"] == a and t["type"] == "Buy" and t["date"] > v["date"])
                pdate = v["date"]
            px, units = None, 1
        else:
            if units <= 1e-6:
                continue
            px, pdate = pb.latest(a)
            value = units * px if px is not None else cost
        tf = flows[a] + [(today, value)]
        lt_days, ltr, str_, _ = tax_rule(a, cls)
        lt_gain = st_gain = 0.0
        if cls != "PPF" and px is not None:
            for l in ls:
                g = l.units * px - l.cost
                if lt_days is not None and (today - l.date).days > lt_days:
                    lt_gain += g
                else:
                    st_gain += g
        first_buy = min((l.date for l in ls), default=today)
        holdings.append({
            "asset": a, "class": cls,
            "platform": plat_trade.get(a) or plat_default.get(cls, "—"),
            "units": units, "avg_cost": cost / units if units else 0, "price": px, "price_date": pdate,
            "invested": cost, "value": value, "gain": value - cost,
            "gain_pct": (value - cost) / cost if cost else None,
            "xirr": xirr(tf), "st_gain": st_gain, "lt_gain": lt_gain,
            "held_days": (today - first_buy).days,
            "stale": pdate is not None and (today - D(pdate)).days > 5 and cls not in ("PPF", "Unlisted", "NPS", "EPF", "P2P Lending"),
        })

    # day change
    yday = (today - dt.timedelta(days=1)).isoformat()
    for h in holdings:
        prev = None
        s = pb.series.get(h["asset"], [])
        older = [p for d, p in s if d < (h["price_date"] or "")]
        if older:
            prev = older[-1]
        h["day_change"] = (h["price"] - prev) * h["units"] if (prev and h["price"]) else 0.0

    # cash
    cash = cash_balances(con)
    cash_total = sum(x["balance"] for x in cash if x["account_type"] == "bank")
    card_due = sum(x["balance"] for x in cash if x["account_type"] == "card" and not x.get("stale"))

    # class roll-up
    by_class = defaultdict(lambda: {"invested": 0.0, "value": 0.0, "flows": [], "day_change": 0.0})
    for h in holdings:
        b = by_class[h["class"]]
        b["invested"] += h["invested"]
        b["value"] += h["value"]
        b["day_change"] += h["day_change"]
    for a, f in flows.items():
        by_class[cls_of[a]]["flows"].extend(f)
    classes = []
    for k, b in by_class.items():
        if b["value"] <= 0 and b["invested"] <= 0:
            continue
        classes.append({"class": k, "invested": b["invested"], "value": b["value"],
                        "gain": b["value"] - b["invested"],
                        "gain_pct": (b["value"] - b["invested"]) / b["invested"] if b["invested"] else None,
                        "xirr": xirr(b["flows"] + [(today, b["value"])]), "day_change": b["day_change"]})
    classes.sort(key=lambda x: -x["value"])

    invested = sum(h["invested"] for h in holdings)
    inv_value = sum(h["value"] for h in holdings)
    all_flows = [f for fs in flows.values() for f in fs] + [(today, inv_value)]

    # realized gains by FY
    def fy(d):
        return f"FY{(d.year if d.month >= 4 else d.year - 1) % 100:02d}-{((d.year + 1 if d.month >= 4 else d.year)) % 100:02d}"
    realized_fy = defaultdict(lambda: {"st": 0.0, "lt": 0.0, "proceeds": 0.0})
    for sd, a, cls, bd, u, cost, proc in realized:
        lt_days = tax_rule(a, cls)[0]
        k = "lt" if lt_days is not None and (sd - bd).days > lt_days else "st"
        realized_fy[fy(sd)][k] += proc - cost
        realized_fy[fy(sd)]["proceeds"] += proc
    cur_fy = fy(today)

    # tax estimate if everything were sold today (equity LTCG exemption 1.25L applied once)
    slab = 0.312
    tax_now = 0.0
    eq_lt = 0.0
    for h in holdings:
        _, ltr, str_, pool = tax_rule(h["asset"], h["class"])
        ltr = slab if ltr == "slab" else ltr
        str_ = slab if str_ == "slab" else str_
        if pool:
            eq_lt += max(0, h["lt_gain"])
        else:
            tax_now += max(0, h["lt_gain"]) * ltr
        tax_now += max(0, h["st_gain"]) * str_
    used = max(0, realized_fy[cur_fy]["lt"])
    tax_now += max(0, eq_lt - max(0, 125000 - used)) * 0.125

    # concentration & allocation
    nw = inv_value + cash_total - card_due
    top = sorted(holdings, key=lambda h: -h["value"])
    alloc = {x["class"]: x["value"] for x in classes}
    if cash_total:
        alloc["Cash"] = cash_total
    tgt = c.get("target_allocation", {})
    total_alloc = sum(alloc.values()) or 1
    allocation = [{"class": k, "value": v, "pct": v / total_alloc, "target": tgt.get(k)} for k, v in alloc.items()]
    for k, t in tgt.items():
        if k not in alloc:
            allocation.append({"class": k, "value": 0, "pct": 0, "target": t})

    platforms = defaultdict(float)
    for h in holdings:
        platforms[h["platform"]] += h["value"]

    insights = build_insights(holdings, classes, top, inv_value, realized_fy[cur_fy], eq_lt, used, today)

    return {
        "asof": dt.datetime.now().isoformat(timespec="seconds"),
        "net_worth": nw, "investments": inv_value, "invested": invested,
        "gain": inv_value - invested, "gain_pct": (inv_value - invested) / invested if invested else None,
        "xirr": xirr(all_flows), "day_change": sum(h["day_change"] for h in holdings),
        "cash": cash_total, "card_due": card_due, "cash_accounts": cash,
        "classes": classes, "holdings": sorted(holdings, key=lambda h: -h["value"]),
        "allocation": allocation, "platforms": [{"platform": k, "value": v} for k, v in sorted(platforms.items(), key=lambda x: -x[1])],
        "realized": [{"fy": k, **v} for k, v in sorted(realized_fy.items())],
        "tax_if_sold_today": tax_now, "ltcg_exemption_left": max(0, 125000 - used),
        "insights": insights,
    }


def build_insights(holdings, classes, top, total, realized_cur, eq_lt, used, today):
    out = []
    if top and total:
        t = top[0]
        if t["value"] / total > 0.12:
            out.append({"level": "warn", "text": f"Concentration: {t['asset']} is {t['value']/total:.0%} of investments."})
        top5 = sum(h["value"] for h in top[:5]) / total
        out.append({"level": "info", "text": f"Top 5 holdings are {top5:.0%} of the portfolio."})
    left = max(0, 125000 - used)
    harvest = [h for h in holdings if tax_rule(h["asset"], h["class"])[3] and h["lt_gain"] > 0]
    if left > 0 and harvest:
        out.append({"level": "tip", "text": f"Tax harvesting: ₹{left:,.0f} of this FY's LTCG exemption is unused. "
                    f"You have ₹{eq_lt:,.0f} of long-term equity gains. Selling and rebuying before 31 Mar books gains tax-free."})
    losers = [h for h in holdings if h["gain"] < -5000 and h["class"] not in ("PPF",)]
    if losers:
        s = ", ".join(f"{h['asset']} (₹{h['gain']:,.0f})" for h in sorted(losers, key=lambda h: h["gain"])[:4])
        out.append({"level": "tip", "text": f"Unrealized losses available to offset gains: {s}."})
    soon = [h for h in holdings if tax_rule(h["asset"], h["class"])[0] and h["st_gain"] > 10000
            and 0 < tax_rule(h["asset"], h["class"])[0] - h["held_days"] < 60]
    for h in soon[:3]:
        out.append({"level": "info", "text": f"{h['asset']} turns long-term in ~{tax_rule(h['asset'], h['class'])[0]-h['held_days']} days. Wait before selling to cut tax."})
    stale = [h["asset"] for h in holdings if h["stale"]]
    if stale:
        out.append({"level": "warn", "text": f"Stale prices (>5 days old): {', '.join(stale)}. Check the price feed mapping in config.json."})
    for c_ in classes:
        if c_["xirr"] is not None and c_["class"] == "Mutual Funds" and c_["xirr"] < 0.08:
            out.append({"level": "warn", "text": f"Mutual fund XIRR is {c_['xirr']:.1%}, below a Nifty-50 index baseline (~11-12% long run). Review the laggard funds."})
    return out


# ---------------------------------------------------------------- history
def history(con=None, step_days=7):
    """Real net worth over time: units held on each date x price on that date (split-adjusted)."""
    con = con or connect()
    c = cfg()
    trades = load_trades(con)
    if not trades:
        return []
    pb = PriceBook(con)
    _, _, splits, _, ppf_int, _ = replay(trades)
    start = D(trades[0]["date"])
    today = dt.date.today()
    dates = []
    d = start
    while d < today:
        dates.append(d)
        d += dt.timedelta(days=step_days)
    dates.append(today)

    by_asset = defaultdict(list)
    for t in trades:
        by_asset[t["asset"]].append(t)
    ppf_trades = [t for t in trades if t["asset_class"] == "PPF"]
    snaps = {r["date"]: json.loads(r["json"]) for r in con.execute("SELECT * FROM snapshots")}

    held_now = {h for h, ls in replay(trades)[0].items() if sum(l.units for l in ls) > 1e-6}
    corr = {a: anchor_factors(ts, pb, a in held_now) for a, ts in by_asset.items()}

    out = []
    for d in dates:
        ds = d.isoformat()
        row = {"date": ds, "invested": 0.0, "value": 0.0, "classes": defaultdict(float)}
        for a, ts in by_asset.items():
            cls = ts[0]["asset_class"]
            if cls == "PPF":
                continue
            sub = [t for t in ts if t["date"] <= ds]
            if not sub:
                continue
            ls, _, _, _, _, _ = replay(sub)
            units = sum(l.units for l in ls[a])
            cost = sum(l.cost for l in ls[a])
            if units <= 1e-9:
                continue
            px = pb.on(a, ds)
            # stored prices are actual traded prices (split adjustment undone at fetch time)
            v = units * px * corr[a](ds) if px is not None else cost
            row["invested"] += cost
            row["value"] += v
            row["classes"][cls] += v
        if ppf_trades:
            pv, pc = ppf_value(ppf_trades, ppf_int, d, c.get("ppf_rate", 0.071))
            if pc:
                row["invested"] += pc
                row["value"] += pv
                row["classes"]["PPF"] += pv
        s = snaps.get(ds)
        row["cash"] = s.get("cash", 0) if s else None
        row["classes"] = dict(row["classes"])
        out.append(row)
    return out


def anchor_factors(ts, pb, held_now):
    """Feeds sometimes miss corporate actions (Indian bonus issues especially), leaving historical
    prices off by an integer factor. The user's own fills are ground truth: where feed and fill
    disagree by >1.5x, scale the feed to the fill for that stretch of time."""
    marks = []        # (date, factor)
    for t in ts:
        if t["type"] in ("Buy", "Sell", "SIP") and t["price"] and t["price"] > 0:
            fp = pb.on(t["asset"], t["date"])
            if fp:
                r = t["price"] / fp
                marks.append((t["date"], r if (r > 1.5 or r < 1 / 1.5) else 1.0))
        elif t["type"] in ("Split", "Bonus"):
            marks.append((t["date"], 1.0))   # after a recorded corporate action the feed is reliable again
    if held_now:
        marks.append(("9999-12-31", 1.0))
    if not any(f != 1.0 for _, f in marks):
        return lambda d: 1.0
    ds = [m[0] for m in marks]

    def f(d):
        i = bisect.bisect_right(ds, d) - 1
        if i < 0:
            return marks[0][1]
        if held_now and i == len(marks) - 2 and marks[i][1] != 1.0:
            return marks[i][1]
        return marks[i][1]
    return f


def cash_balances(con):
    from .cashflow import accounts
    return accounts(con)


def snapshot(con=None):
    con = con or connect()
    s = compute(con)
    slim = {k: s[k] for k in ("net_worth", "investments", "invested", "cash", "card_due", "xirr")}
    slim["classes"] = {x["class"]: x["value"] for x in s["classes"]}
    con.execute("INSERT OR REPLACE INTO snapshots(date,json) VALUES(?,?)", (dt.date.today().isoformat(), json.dumps(slim)))
    con.commit()
    return s
