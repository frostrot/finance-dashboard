"""Goals. FIRE (financial independence): how far the investable net worth is from a corpus that pays a target monthly
income for life, and when it gets there at the current investing pace.

All amounts are in today's rupees unless named `_nominal`/`_future`; growth uses the real (after-inflation) return,
so contributions are assumed to rise with inflation.

  annual_need       = 12 x monthly_passive_income
  target_today      = annual_need / swr                         (5 L/month at SWR 3.5 % -> Rs 17.14 Cr)
  investable_now    = investments + bank cash - card dues, minus excluded classes (default: primary residence,
                      illiquid unlisted); EPF/PPF/NPS included when include_locked (flagged locked)
  progress          = investable_now / target_today
  C (annual)        = 12 x mean monthly net investing over the last 12 complete months
                      (net invested from cash, + payroll contributions such as EPF when include_locked)
  years_to_fi  n    = ln((T r + C) / (P r + C)) / ln(1 + r)        r = real return, P = investable_now, T = target_today
                      (r = 0: n = (T - P) / C; P >= T: 0; unreachable when the denominator or the ratio is <= 0)
  target_future     = target_today x (1 + inflation)^n             (the same corpus in rupees of the FI year)
  required_monthly  = (T - P (1 + r)^m) r / ((1 + r)^m - 1) / 12   m = years until the target year/age (>= 0)
  projection[k]     = P (1 + r)^k + C ((1 + r)^k - 1) / r          for k = 0 .. ceil(n) + 5 (40 years when unreachable);
                      nominal = today's x (1 + inflation)^k
"""
import datetime as dt
import math

DEFAULTS = {"swr": (0.035, "Safe withdrawal rate", "ratio",
                    "Share of the corpus withdrawn per year; 3.5 % is a conservative rate for a long (40+ year) retirement"),
            "inflation": (0.06, "Inflation", "ratio", "Expected annual inflation, to express the target in future rupees"),
            "real_return": (0.05, "Real return", "ratio", "Expected annual return after inflation on the investable corpus"),
            "include_locked": (True, "Include locked retirement money", "bool",
                               "Count EPF/PPF/NPS (withdrawable at retirement age) in the investable corpus"),
            "exclude_classes": (["Real Estate", "Primary Residence", "Unlisted"], "Excluded asset classes", "list",
                                "A home you live in and illiquid unlisted shares don't pay for living expenses"),
            "target_year": (None, "Target year", "year", "Reach FI by this year (optional)"),
            "target_age": (None, "Target age", "years", "Reach FI by this age (optional; needs birth_year)"),
            "birth_year": (None, "Birth year", "year", "Used with target_age")}
LOCKED = {"EPF", "PPF", "NPS"}


def _cfg(goal_cfg):
    out, src = {}, {}
    for k, (default, *_rest) in DEFAULTS.items():
        if goal_cfg.get(k) is not None:
            out[k], src[k] = goal_cfg[k], "config"
        else:
            out[k], src[k] = default, "default"
    return out, src


def years_to_target(p, c, t, r):
    """Years until p (+ c per year) grows at r to t. None when unreachable."""
    if p >= t:
        return 0.0
    if r == 0:
        return (t - p) / c if c > 0 else None
    num, den = t * r + c, p * r + c
    if den <= 0 or num / den <= 0:
        return None
    n = math.log(num / den) / math.log(1 + r)
    return n if n >= 0 else None


def required_annual(p, t, r, m):
    if m <= 0:
        return None
    if r == 0:
        return max(0.0, (t - p) / m)
    g = (1 + r) ** m
    return max(0.0, (t - p * g) * r / (g - 1))


def corpus_after(p, c, r, k):
    g = (1 + r) ** k
    return p * g + (c * (g - 1) / r if r else c * k)


def fire(p, accts, series, goal_cfg, today=None):
    """p: portfolio.compute(); accts: accounts.accounts(); series: cashflow.monthly over >= 13 months."""
    today = today or dt.date.today()
    if not goal_cfg or not goal_cfg.get("monthly_passive_income"):
        return None
    a, src = _cfg(goal_cfg)
    m_income = float(goal_cfg["monthly_passive_income"])
    excl = set(a["exclude_classes"] or [])
    included, excluded = [], []
    for c in p["classes"]:
        item = {"key": c["class"], "label": c["class"], "value": c["value"]}
        if c["class"] in excl:
            excluded.append({**item, "reason": "excluded class (config analytics.goals.fire.exclude_classes)"})
        elif c["class"] in LOCKED and not a["include_locked"]:
            excluded.append({**item, "reason": "locked until withdrawal age (include_locked is false)"})
        else:
            included.append({**item, "locked": c["class"] in LOCKED})
    cash = sum(x["balance"] for x in accts if x["account_type"] == "bank")
    cards = sum(x["balance"] for x in accts if x["account_type"] == "card")
    included.append({"key": "Cash", "label": "Cash", "value": cash, "locked": False})
    if cards:
        included.append({"key": "cards", "label": "Credit card dues", "value": -cards, "locked": False})
    P = sum(x["value"] for x in included)
    T = 12 * m_income / a["swr"]
    r, infl = a["real_return"], a["inflation"]
    complete = [s for s in series if s["status"] == "complete"][-12:]
    per_month = [s["net_invested"] + (s["payroll_invested"] if a["include_locked"] else 0) for s in complete]
    monthly = sum(per_month) / len(per_month) if per_month else 0.0
    C = 12 * monthly
    n = years_to_target(P, C, T, r)
    fi_date = (today + dt.timedelta(days=round(n * 365.25))).isoformat() if n is not None else None
    ty = a["target_year"] or ((a["birth_year"] + a["target_age"]) if a["birth_year"] and a["target_age"] else None)
    m_years = ((dt.date(int(ty), today.month, min(today.day, 28)) - today).days / 365.25) if ty else None
    req = required_annual(P, T, r, m_years) if m_years is not None else None
    horizon = (math.ceil(n) + 5) if n is not None else 40
    proj = []
    for k in range(0, horizon + 1):
        ct = corpus_after(P, C, r, k)
        f = (1 + infl) ** k
        proj.append({"year": today.year + k, "corpus_today": ct, "corpus_nominal": ct * f, "target_today": T,
                     "target_nominal": T * f})
    assumptions = [{"key": "monthly_passive_income", "label": "Monthly passive income (today's rupees)",
                    "value": m_income, "unit": "inr", "source": "config",
                    "config_path": "analytics.goals.fire.monthly_passive_income",
                    "explanation": "The income the corpus must pay every month, in today's money"}]
    for k, (_d, label, unit, expl) in DEFAULTS.items():
        assumptions.append({"key": k, "label": label, "value": a[k], "unit": unit, "source": src[k],
                            "config_path": f"analytics.goals.fire.{k}", "explanation": expl})
    return {
        "monthly_passive_income": m_income, "swr": a["swr"], "inflation": infl, "real_return": r,
        "target_corpus_today": T,
        "target_corpus_future": T * (1 + infl) ** n if n is not None else None,
        "investable_now": P, "breakdown": {"included": included, "excluded": excluded},
        "progress": P / T if T else None,
        "trailing_12m_net_investing": monthly,
        "window": {"from": complete[0]["month"], "to": complete[-1]["month"], "months": len(complete)} if complete else None,
        "years_to_fi": n, "fi_date": fi_date,
        "target_year": int(ty) if ty else None, "target_age": a["target_age"],
        "required_monthly_investment": req / 12 if req is not None else None,
        "projection": proj, "assumptions": assumptions,
        "formulas": {"target_corpus_today": "12 x monthly_passive_income / swr",
                     "progress": "investable_now / target_corpus_today",
                     "years_to_fi": "ln((T r + C) / (P r + C)) / ln(1 + r); C = 12 x trailing_12m_net_investing",
                     "target_corpus_future": "target_corpus_today x (1 + inflation)^years_to_fi",
                     "required_monthly_investment": "(T - P (1 + r)^m) r / ((1 + r)^m - 1) / 12, m = years to target",
                     "projection": "P (1 + r)^k + C ((1 + r)^k - 1) / r, nominal = x (1 + inflation)^k"},
    }
