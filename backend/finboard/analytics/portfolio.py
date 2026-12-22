"""Valuation engine: FIFO lots, holdings, XIRR, real historical net worth, capital-gains estimate.

Reads storage only through analytics/store.py (schema v3 views). Valuation by instrument kind:
  priced instruments  units x latest price (v_prices)
  EPF / NPS / PPF     latest dated value (v_valuations) + contributions since it at cost + interest accrued since it
                      at the configured rate (epf_rate / ppf_rate; NPS is market-linked, so no accrual). EPF credits
                      interest yearly, so this FY's interest accrues from 1 April on the opening balance.
                      Without a valuation: PPF = contributions + credited interest + accrual; EPF/NPS = cost.
"""
import bisect
import datetime as dt
import json
from collections import defaultdict

from ..core.config import load_config
from . import benchmark, store
from .sense import rupees

D = dt.date.fromisoformat
VALUED = {"EPF", "NPS", "PPF"}
UNKNOWN_PLATFORM = ("Unknown", "unknown")          # (label, key) when no evidence says where a holding is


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
LTCG_EXEMPTION = 125000            # s.112A, per person and financial year
CESS = 1.04                        # health and education cess on top of every rate
SLAB = 0.312                       # the 30% slab with cess; config analytics.tax_slab_rate overrides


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
    __slots__ = ("date", "units", "cost", "acct")

    def __init__(self, date, units, cost, acct=None):
        self.date, self.units, self.cost, self.acct = date, units, cost, acct


def multi_account(trades):
    """Instruments traded through more than one account (e.g. the same share in the user's and a family member's
    demat). Each account is then its own position: its own FIFO lots, flows and platform."""
    accts = defaultdict(set)
    for t in trades:
        if t.get("platform_key"):
            accts[t["asset"]].add(t["platform_key"])
    return {a for a, s in accts.items() if len(s) > 1}


def position_of(t, multi):
    """(instrument key, account key or None): account only for instruments held through several accounts."""
    return (t["asset"], t.get("platform_key") if t["asset"] in multi else None)


def position_flows(trades, multi):
    """Dated cash flows per position (buys negative, sells positive), the same basis as replay()'s per-asset flows."""
    out = defaultdict(list)
    for t in trades:
        if t["type"] in ("Buy", "SIP"):
            out[position_of(t, multi)].append((D(t["date"]), -t["amount"]))
        elif t["type"] == "Sell":
            out[position_of(t, multi)].append((D(t["date"]), t["amount"]))
    return out


def replay(trades, multi=None):
    """Replay trades per asset with FIFO. Returns open lots, realized gains, split factors and cash flows.
    An instrument held through several accounts (multi_account) is replayed per account: a sale consumes only that
    account's lots, and each lot carries its account in `acct`."""
    multi = multi_account(trades) if multi is None else multi
    lots = defaultdict(list)
    realized = []                       # (sell_date, asset, cls, buy_date, units, cost, proceeds, account of the position)
    splits = defaultdict(list)          # asset -> [(date, factor)]
    flows = defaultdict(list)           # asset -> [(date, amount)]
    ppf_interest = []                   # (date, amount)
    deficit = defaultdict(float)        # units sold with no matching buy yet
    deficit_px = {}
    cls_of = {}
    for t in trades:
        a, cls, typ, d = t["asset"], t["asset_class"], t["type"], D(t["date"])
        u, amt = t["units"], t["amount"]
        acct = position_of(t, multi)[1]
        pk = (a, acct)
        cls_of[a] = cls
        mine = [l for l in lots[a] if l.acct == acct]
        held = sum(l.units for l in mine)
        if typ in ("Buy", "SIP"):
            flows[a].append((d, -amt))
            if deficit[pk] > 1e-9 and u > 0:
                # closes an earlier sell that had no recorded buy (gap in the source log)
                take = min(deficit[pk], u)
                sd, spx = deficit_px[pk]
                realized.append((sd, a, cls, d, take, amt * take / u, take * spx, acct))
                deficit[pk] -= take
                amt -= amt * take / u
                u -= take
            if u > 1e-9:
                lots[a].append(Lot(d, u, amt, acct))
        elif typ == "Split":
            # sheet logs a split as "extra units"; convert to a ratio and scale existing lots (cost kept)
            if held > 0:
                f = (held + u) / held
                for l in mine:
                    l.units *= f
                if not any(sd == d for sd, _ in splits[a]):          # one factor per corporate action
                    splits[a].append((d, f))
        elif typ == "Bonus":
            if held > 0 and not any(sd == d for sd, _ in splits[a]):
                splits[a].append((d, (held + u) / held))   # price feeds adjust bonus like a split
            lots[a].append(Lot(d, u, 0.0, acct))           # tax: bonus acquired on allotment at nil cost
        elif typ == "Interest":
            if cls == "PPF":
                ppf_interest.append((d, amt))
                lots[a].append(Lot(d, 0.0, 0.0, acct))
        elif typ == "Sell":
            flows[a].append((d, amt))
            rem = u
            px = amt / u if u else 0
            while rem > 1e-9 and mine:
                l = mine[0]
                take = min(l.units, rem)
                cost = l.cost * (take / l.units) if l.units else 0
                realized.append((d, a, cls, l.date, take, cost, take * px, acct))
                l.units -= take
                l.cost -= cost
                rem -= take
                if l.units <= 1e-9:
                    mine.pop(0)
                    lots[a].remove(l)
            if rem > 1e-9:
                deficit[pk] += rem
                deficit_px[pk] = (d, px)
    return lots, realized, splits, flows, ppf_interest, cls_of



def load_trades(con):
    """Trades in replay order (same-day buys before sells, so intraday round trips net out)."""
    return store.trades(con, asc=True)


class PriceBook:
    def __init__(self, con):
        self.series = defaultdict(list)
        for r in store.price_rows(con):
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



def _member(v):
    try:
        d = json.loads(v.get("detail") or "{}")
    except (TypeError, ValueError):
        d = {}
    return d.get("member") if isinstance(d, dict) else None


def combine_valuations(vals, transfers=(), today=None):
    """One valuation for an instrument held through several members/accounts (RULINGS N2).

    Valuations are grouped by (account, member ID); each group's latest row counts (a passbook 'closing' wins a tie);
    the instrument's value is the sum over groups. A transferred/closed member's zero balance therefore zeroes only that
    member, never the instrument. Aggregate rows without a member (e.g. an all-members interest notice) are ignored
    when member rows exist. `as_of` is the latest date among groups with a non-zero balance: contributions after it
    are added at cost.

    `transfers` ([{member, date, amount}], money moved out of a member ID into a later one, dated up to `today`): from
    its date the member's last balance no longer counts (the money left it), and the moved amount counts in transit
    until a later member shows a balance after that date, or moves it on with its own transfer. Money changing employer
    is thus never lost while it moves and never counted in two member IDs. -> {"value", "as_of", "contributed",
    "members"} or None."""
    if not vals:
        return None
    rows = [v for v in vals if _member(v)] or list(vals)
    latest = {}
    rank = lambda v: (v["as_of"][:10], 1 if '"closing"' in (v.get("detail") or "") else 0)
    out_on = {}
    for t in transfers:
        out_on.setdefault(t["member"], []).append(t["date"][:10])
    for v in rows:
        if not (v.get("value") or 0) and any(d > v["as_of"][:10] for d in out_on.get(_member(v), ())):
            continue        # a zero balance dated before the member moved its money out is mis-dated, not empty
        k = (v.get("account_id"), _member(v))
        if k not in latest or rank(v) >= rank(latest[k]):
            latest[k] = v
    if not latest:
        return None
    cut = (today.isoformat() if hasattr(today, "isoformat") else str(today)[:10]) if today else None
    moves = [t for t in transfers if cut is None or t["date"][:10] <= cut]
    for t in moves:
        d = t["date"][:10]
        for k, v in list(latest.items()):
            if k[1] == t["member"] and v["as_of"][:10] <= d:     # the member's balance before it moved out
                latest[k] = {**v, "value": 0.0, "contributed": None if v.get("contributed") is None else 0.0}
    real = list(latest.values())
    live = [v for v in real if (v.get("value") or 0) > 0] or real
    as_of = max(v["as_of"] for v in live)
    for t in moves:
        d = t["date"][:10]
        shown = any(_member(v) not in (None, t["member"]) and v["as_of"][:10] > d and (v.get("value") or 0) > 0 for v in rows)
        moved_on = any(x["member"] != t["member"] and x["date"][:10] > d for x in moves)
        if not shown and not moved_on:
            # in transit: the moved amount, less the member's contributions after `as_of` (added at cost by the caller
            # with every other contribution after it). A transit never moves `as_of`, so contributions to other member
            # IDs around the move still count.
            later = sum(a for dd, a in t.get("contributions", ()) if as_of[:10] < dd <= d)
            latest[(None, t["member"], "transit")] = {"as_of": d, "value": t["amount"] - later, "contributed": None,
                                                      "detail": json.dumps({"member": t["member"], "kind": "transit"})}
    contributed = [v.get("contributed") for v in real]
    return {"value": sum(v.get("value") or 0 for v in latest.values()), "as_of": as_of,
            "contributed": sum(contributed) if contributed and all(x is not None for x in contributed) else None,
            "members": len({k[1] for k in latest})}


def valued_holding(asset, cls, trades_a, interest, vals, today, c, transfers=()):
    """(value, cost, as_of) for EPF/NPS/PPF: the per-member sum of latest valuations (combine_valuations) +
    contributions since + accrual."""
    rate = {"EPF": c.get("epf_rate", 0.0825), "PPF": c.get("ppf_rate", 0.071)}.get(cls, 0.0)
    buys = [t for t in trades_a if t["type"] in ("Buy", "SIP")]
    cost = sum(t["amount"] for t in buys)
    v = combine_valuations(vals, transfers if cls == "EPF" else (), today)
    if v is None:
        if cls == "PPF":
            value, contrib = ppf_value(trades_a, interest, today, rate)
            return value, contrib, today.isoformat()
        return cost, cost, today.isoformat()
    asof = D(v["as_of"][:10])
    after = [t for t in buys if asof < D(t["date"]) <= today]
    value = v["value"] + sum(t["amount"] for t in after)
    fy0 = dt.date(today.year if today.month >= 4 else today.year - 1, 4, 1)
    if cls == "EPF" and asof >= fy0:
        # EPF credits interest once a year (after 31 Mar), so a mid-year balance holds no interest for this FY yet:
        # accrue on the FY opening balance from 1 Apr and on each contribution this FY from its date
        fy_buys = [t for t in buys if fy0 <= D(t["date"]) <= today]
        opening = v["value"] - sum(t["amount"] for t in fy_buys if D(t["date"]) <= asof)
        value += opening * rate * (today - fy0).days / 365
        value += sum(t["amount"] * rate * (today - D(t["date"])).days / 365 for t in fy_buys)
    else:
        value += v["value"] * rate * max(0, (today - asof).days) / 365
        value += sum(t["amount"] * rate * max(0, (today - D(t["date"])).days) / 365 for t in after)
    if v.get("contributed"):
        cost = max(cost, v["contributed"] + sum(t["amount"] for t in after))
    return value, cost, v["as_of"][:10]


def platform_of(plat, asset):
    """(label, key) for a holding: the evidence-based platform, or UNKNOWN_PLATFORM."""
    pl = plat.get(asset)
    return (pl[0], pl[1]) if pl and pl[0] else UNKNOWN_PLATFORM


def platforms_for(con, trades, c):
    """instrument key -> (platform label, platform key), from evidence only: the depository statement beats the account
    of the instrument's latest trade (set from its document or message). No evidence: absent (shown as Unknown)."""
    out = {}
    for t in trades:
        if t.get("platform"):
            out[t["asset"]] = (t["platform"], t.get("platform_key"))
    keys = {t["platform"].lower(): t["platform_key"] for t in trades if t.get("platform") and t.get("platform_key")}
    key_of = lambda label: keys.get(label.lower()) or f"platform:{label.lower()}"   # one key per platform name
    from ..core.parsers import MF_PLATFORM
    mf = {t["asset"] for t in trades if t.get("asset_class") == "Mutual Funds"}
    for r in store.reconciliation(con):
        if r.get("platform"):
            pl = MF_PLATFORM.get(r["platform"], r["platform"]) if r["instrument_key"] in mf else r["platform"]
            out[r["instrument_key"]] = (pl, key_of(pl))       # a broker's MF product keeps its own name (Coin)
    return out


# ---------------------------------------------------------------- main computation
def compute(con=None, today=None):
    assert con is not None, "pass a v3 connection"
    c = cfg()
    trades = load_trades(con)
    multi = multi_account(trades)
    lots, realized, splits, flows, ppf_int, cls_of = replay(trades, multi)
    pb = PriceBook(con)
    today = today or dt.date.today()
    plat_trade = platforms_for(con, trades, c)
    names = {t["asset"]: t["name"] for t in trades}
    acct_label = {t["platform_key"]: t["platform"] for t in trades if t.get("platform_key")}
    acct_investor = {t["platform_key"]: t.get("investor") for t in trades if t.get("platform_key")}
    asset_investor = {t["asset"]: t.get("investor") for t in trades}
    investor_of = lambda a, acct: acct_investor.get(acct) if acct else asset_investor.get(a)      # None = the user
    pflows = position_flows(trades, multi)
    vals = defaultdict(list)
    epf_moves = store.epf_transfers(con)
    for v in store.valuations(con):
        vals[v["instrument"]].append(v)
    by_asset = defaultdict(list)
    for t in trades:
        by_asset[t["asset"]].append(t)

    def day_change(key, price, pdate, units):
        older = [p for d, p in pb.series.get(key, []) if d < (pdate or "")]
        return (price - older[-1]) * units if (older and price) else 0.0

    def priced(a, cls, ls, px, pdate, fl, plat):
        """Holding row for open lots `ls` of one instrument (all its accounts, or one account's position)."""
        units = sum(l.units for l in ls)
        cost = sum(l.cost for l in ls)
        value = units * px if px is not None else cost
        lt_days = tax_rule(names.get(a, a), cls)[0]
        lt_gain = st_gain = soon_gain = 0.0
        soon_days = None
        if px is not None:
            for l in ls:
                g = l.units * px - l.cost
                if lt_days is not None and (today - l.date).days > lt_days:
                    lt_gain += g
                else:
                    st_gain += g
                    wait = lt_days + 1 - (today - l.date).days if lt_days is not None else None
                    if g > 0 and wait is not None and wait <= 60:         # this lot turns long-term soon
                        soon_gain += g
                        soon_days = wait if soon_days is None else min(soon_days, wait)
        first_buy = min((l.date for l in ls), default=today)
        return {
            "key": a, "asset": names.get(a, a), "class": cls,
            # platform only from evidence (trades' accounts, statements, config); never guessed (UNKNOWN otherwise)
            "platform": plat[0], "platform_key": plat[1],
            "units": units, "avg_cost": cost / units if units else 0, "price": px, "price_date": pdate,
            "invested": cost, "value": value, "gain": value - cost,
            "gain_pct": (value - cost) / cost if cost else None,
            "xirr": xirr(fl + [(today, value)]), "st_gain": st_gain, "lt_gain": lt_gain,
            "lt_soon_days": soon_days, "lt_soon_gain": soon_gain, "investor": investor_of(a, plat[1] if a in multi else None),
            "held_days": (today - first_buy).days,
            "stale": pdate is not None and (today - D(pdate)).days > 5 and cls not in ("PPF", "Unlisted", "NPS", "EPF", "P2P Lending"),
            "day_change": day_change(a, px, pdate, units),
        }

    holdings = []
    for a, ls in lots.items():
        cls = cls_of[a]
        if cls in VALUED:
            if not by_asset[a]:
                continue
            value, cost, pdate = valued_holding(a, cls, by_asset[a], [x for x in ppf_int] if cls == "PPF" else [],
                                                vals.get(a, []), today, c, epf_moves)
            if value <= 0 and cost <= 0:
                continue
            first_buy = min((l.date for l in ls), default=today)
            holdings.append({
                "key": a, "asset": names.get(a, a), "class": cls,
                "platform": platform_of(plat_trade, a)[0], "platform_key": platform_of(plat_trade, a)[1],
                "units": 1, "avg_cost": cost, "price": None, "price_date": pdate,
                "invested": cost, "value": value, "gain": value - cost,
                "gain_pct": (value - cost) / cost if cost else None,
                "xirr": xirr(flows[a] + [(today, value)]), "st_gain": 0.0, "lt_gain": 0.0,
                "held_days": (today - first_buy).days, "stale": False, "day_change": 0.0,
            })
            continue
        if sum(l.units for l in ls) <= 1e-6:
            continue
        px, pdate = pb.latest(a)
        if a not in multi:
            holdings.append(priced(a, cls, ls, px, pdate, flows[a], platform_of(plat_trade, a)))
            continue
        # held through several accounts: one position per account, and the instrument row is their sum
        positions = []
        for acct in sorted({l.acct for l in ls}, key=lambda x: x or ""):
            pls = [l for l in ls if l.acct == acct]
            if sum(l.units for l in pls) <= 1e-6:
                continue
            plat = (acct_label.get(acct, acct), acct) if acct else platform_of(plat_trade, a)
            positions.append(priced(a, cls, pls, px, pdate, pflows[(a, acct)], plat))
        h = priced(a, cls, [l for l in ls if l.units > 1e-9], px, pdate, flows[a], UNKNOWN_PLATFORM)
        if len(positions) == 1:
            h["platform"], h["platform_key"] = positions[0]["platform"], positions[0]["platform_key"]
        else:
            h["platform"], h["platform_key"] = " + ".join(x["platform"] for x in positions), None
        h["positions"] = sorted(positions, key=lambda x: -x["value"])
        holdings.append(h)

    # cash
    cash = cash_balances(con, today)
    cash_total = sum(x["balance"] for x in cash if x["account_type"] == "bank")
    card_due = sum(x["balance"] for x in cash if x["account_type"] == "card")   # stale cards still owe (RULINGS C9)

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
    pool_lt = defaultdict(float)                     # investor -> this FY's realised long-term gains that use the exemption
    for sd, a, cls, bd, u, cost, proc, acct in realized:
        lt_days, _, _, pool = tax_rule(names.get(a, a), cls)
        k = "lt" if lt_days is not None and (sd - bd).days > lt_days else "st"
        if k == "lt" and pool and fy(sd) == fy(today):
            pool_lt[investor_of(a, acct)] += proc - cost
        realized_fy[fy(sd)][k] += proc - cost
        realized_fy[fy(sd)]["proceeds"] += proc

    taxes = tax_estimate(holdings, pool_lt, float((c.get("analytics") or {}).get("tax_slab_rate") or SLAB))

    # concentration & allocation
    nw = inv_value + cash_total - card_due
    top = sorted(holdings, key=lambda h: -h["value"])
    alloc = {x["class"]: x["value"] for x in classes}
    if cash_total:
        alloc["Cash"] = cash_total
    tgt = {k: v for k, v in (c.get("target_allocation") or {}).items()          # skip "_comment" and other notes
           if not k.startswith("_") and isinstance(v, (int, float))}
    total_alloc = sum(alloc.values()) or 1
    allocation = [{"class": k, "value": v, "pct": v / total_alloc, "target": tgt.get(k)} for k, v in alloc.items()]
    for k, t in tgt.items():
        if k not in alloc:
            allocation.append({"class": k, "value": 0, "pct": 0, "target": t})

    platforms = defaultdict(float)
    for h in holdings:
        for x in h.get("positions") or [h]:
            platforms[x["platform"]] += x["value"]

    bench = benchmark.compute(con, trades, classes, today, xirr)
    insights = build_insights(holdings, classes, top, inv_value, taxes, bench)

    return {
        "asof": dt.datetime.now().isoformat(timespec="seconds"),
        "net_worth": nw, "investments": inv_value, "invested": invested,
        "gain": inv_value - invested, "gain_pct": (inv_value - invested) / invested if invested else None,
        "xirr": xirr(all_flows), "day_change": sum(h["day_change"] for h in holdings),
        "cash": cash_total, "card_due": card_due, "cash_accounts": cash,
        "classes": classes, "holdings": sorted(holdings, key=lambda h: -h["value"]),
        "allocation": allocation, "platforms": [{"platform": k, "value": v} for k, v in sorted(platforms.items(), key=lambda x: -x[1])],
        "realized": [{"fy": k, **v} for k, v in sorted(realized_fy.items())],
        "tax_if_sold_today": sum(x["tax"] for x in taxes), "tax_by_investor": taxes,
        "ltcg_exemption_left": next((x["exemption_left"] for x in taxes if x["investor"] is None), LTCG_EXEMPTION),
        "insights": insights, "benchmark": bench,
    }



def by_position(holdings):
    """(holding, position) pairs: an instrument held through several accounts counts once per account."""
    return [(h, x) for h in holdings for x in h.get("positions") or [h]]


def tax_estimate(holdings, pool_lt, slab=SLAB):
    """Tax if everything were sold today, per person: the equity long-term exemption and loss set-off belong to one PAN,
    never to a household. `pool_lt` is each person's realised equity long-term gain this FY (it has used the exemption).
    Set-off follows the Income-tax Act: a short-term loss reduces any capital gain (the highest-taxed first), a
    long-term loss only long-term gains; crypto losses offset nothing (s.115BBH); P2P interest is income, not a gain."""
    people = {}
    for h, x in by_position(holdings):
        g = people.setdefault(x.get("investor"), {"lt": 0.0, "st": 0.0, "flat": 0.0, "st_slab": 0.0, "st_eq": 0.0, "lt_other": 0.0, "lt_eq": 0.0})
        lt_days, ltr, str_, pool = tax_rule(h["asset"], h["class"])
        g["lt"] += x["lt_gain"]
        g["st"] += x["st_gain"]
        if h["class"] == "Crypto":
            g["flat"] += max(0.0, x["st_gain"]) * str_
        elif h["class"] == "P2P Lending":
            g["flat"] += max(0.0, x["st_gain"]) * slab / CESS
        elif ltr == 0.0:
            continue                                                     # exempt (PPF, EPF, gold bonds held to maturity)
        else:
            g["st_slab" if str_ == "slab" else "st_eq"] += x["st_gain"]
            g["lt_eq" if pool else "lt_other"] += x["lt_gain"]
    out = []
    for who in sorted(people.keys() | pool_lt.keys(), key=lambda w: (w is not None, w or "")):
        g = people.get(who) or {}
        b = {k: g.get(k, 0.0) for k in ("st_slab", "st_eq", "lt_other", "lt_eq")}
        for losers, winners in ((("lt_other", "lt_eq"), ("lt_other", "lt_eq")), (("st_slab", "st_eq"), ("st_slab", "st_eq", "lt_other", "lt_eq"))):
            for a in losers:
                for w in winners:
                    if b[a] < 0 < b[w]:
                        use = min(-b[a], b[w])
                        b[a] += use
                        b[w] -= use
        left = max(0.0, LTCG_EXEMPTION - max(0.0, pool_lt.get(who, 0.0)))
        due = (g.get("flat", 0.0) + max(0.0, b["st_slab"]) * slab / CESS + max(0.0, b["st_eq"]) * 0.20
               + max(0.0, b["lt_other"]) * 0.125 + max(0.0, b["lt_eq"] - left) * 0.125)
        gains = sum(max(0.0, x["lt_gain"]) for h, x in by_position(holdings)
                    if x.get("investor") == who and tax_rule(h["asset"], h["class"])[3])
        out.append({"investor": who, "tax": due * CESS, "exemption_left": left, "harvestable": min(left, gains),
                    "lt": g.get("lt", 0.0), "st": g.get("st", 0.0)})
    return out


def can_offset(cls):
    """Whether a loss on this asset class can be set off against other gains (crypto losses cannot, in India)."""
    return cls not in ("PPF", "EPF", "NPS", "Crypto", "P2P Lending")


def build_insights(holdings, classes, top, total, taxes, bench=None):
    out = []
    if top and total:
        t = top[0]
        if t["value"] / total > 0.12:
            out.append({"level": "warn", "text": f"Concentration: {t['asset']} is {t['value']/total:.0%} of investments."})
        top5 = sum(h["value"] for h in top[:5]) / total
        out.append({"level": "info", "text": f"Top 5 holdings are {top5:.0%} of the portfolio."})
    for x in taxes:
        if x["harvestable"] >= 5000:
            whose = "your" if x["investor"] is None else f"{x['investor']}’s"
            out.append({"level": "tip", "text": f"Tax harvesting: {rupees(x['harvestable'])} of {whose} long-term equity gains can be booked "
                        "tax-free by selling and rebuying before 31 Mar (within this year’s ₹1.25L exemption)."})
    losers = [h for h in holdings if h["gain"] < -5000 and can_offset(h["class"])]
    if losers:
        s = ", ".join(f"{h['asset']} ({rupees(h['gain'])})" for h in sorted(losers, key=lambda h: h["gain"])[:4])
        out.append({"level": "tip", "text": f"Unrealised losses that could offset gains: {s}."})
    soon = [h for h in holdings if (h.get("lt_soon_gain") or 0) > 10000]
    for h in sorted(soon, key=lambda h: h["lt_soon_days"])[:3]:
        out.append({"level": "info", "text": f"{rupees(h['lt_soon_gain'])} of gains on {h['asset']} turn long-term within 60 days "
                    f"(the first in {h['lt_soon_days']}). Waiting cuts the tax on them."})
    stale = [h["asset"] for h in holdings if h["stale"]]
    if stale:
        out.append({"level": "warn", "text": f"Stale prices (>5 days old): {', '.join(stale)}. Check the price feed mapping in config.json."})
    for r in (bench or {}).get("rows", []):
        if r["class"] == "Mutual Funds" and None not in (r["xirr"], r["benchmark_xirr"]) and r["benchmark_xirr"] - r["xirr"] > 0.01:
            out.append({"level": "warn", "text": f"Your mutual funds returned {r['xirr']:.1%} a year; the same money on the same dates in a "
                        f"{bench['name']} would have returned {r['benchmark_xirr']:.1%} ({rupees(r['benchmark_value'] - r['value'])} more today)."})
    return out



# ---------------------------------------------------------------- history
def history(con=None, step_days=7, dates=None):
    """Real net worth over time: units held on each date x price on that date (split-adjusted).
    `dates` (iterable of datetime.date) values exactly those days instead of stepping every `step_days`."""
    assert con is not None, "pass a v3 connection"
    c = cfg()
    trades = load_trades(con)
    if not trades:
        return []
    pb = PriceBook(con)
    multi = multi_account(trades)
    _, _, splits, _, ppf_int, _ = replay(trades, multi)
    start = D(trades[0]["date"])
    today = dt.date.today()
    if dates is not None:
        dates = sorted({x for x in dates if start <= x <= today})
    else:
        dates = []
        d = start
        while d < today:
            dates.append(d)
            d += dt.timedelta(days=step_days)
        dates.append(today)

    by_asset = defaultdict(list)
    for t in trades:
        by_asset[t["asset"]].append(t)
    vals = defaultdict(list)
    epf_moves = store.epf_transfers(con)
    for v in store.valuations(con):
        vals[v["instrument"]].append(v)
    snaps = store.snapshots(con)

    held_now = {h for h, ls in replay(trades, multi)[0].items() if sum(l.units for l in ls) > 1e-6}
    corr = {a: anchor_factors(ts, pb, a in held_now) for a, ts in by_asset.items()}

    out = []
    for d in dates:
        ds = d.isoformat()
        row = {"date": ds, "invested": 0.0, "value": 0.0, "classes": defaultdict(float)}
        for a, ts in by_asset.items():
            cls = ts[0]["asset_class"]
            sub = [t for t in ts if t["date"] <= ds]
            if not sub:
                continue
            if cls in VALUED:        # same rule as compute(): latest valuation known on that day + contributions + accrual
                v, cost, _ = valued_holding(a, cls, sub, [x for x in ppf_int if x[0] <= d] if cls == "PPF" else [],
                                            [x for x in vals.get(a, []) if x["as_of"][:10] <= ds], d, c, epf_moves)
                row["invested"] += cost
                row["value"] += v
                row["classes"][cls] += v
                continue
            ls, _, _, _, _, _ = replay(sub, multi)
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



def cash_balances(con, today=None):
    from .accounts import accounts
    return accounts(con, today)


def snapshot(con=None):
    assert con is not None, "pass a v3 connection"
    s = compute(con)
    slim = {k: s[k] for k in ("net_worth", "investments", "invested", "cash", "card_due", "xirr")}
    slim["classes"] = {x["class"]: x["value"] for x in s["classes"]}
    # each priced holding as seen now: tomorrow's "since yesterday" compares against exactly this (analytics/moves.py)
    slim["holdings"] = {h["key"]: [h["units"], h["price"]] for h in s["holdings"] if h["price"] is not None and h["class"] not in VALUED}
    store.write_snapshot(con, dt.date.today().isoformat(), slim)
    return s
