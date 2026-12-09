"""Price feeds. All free, keyless endpoints. Every fetcher fails soft: a dead feed keeps the last known price."""
from ..core.config import load_config
import datetime as dt
import json
import re
import time
from urllib.parse import quote

import requests


UA = {"User-Agent": "Mozilla/5.0 (Macintosh) finboard/1.0"}
S = requests.Session()
S.headers.update(UA)


def cfg():
    return load_config()


# ---------------------------------------------------------------- providers
def yahoo_chart(symbol, rng="5d", interval="1d", raw=True):
    """Returns (latest, {date: close}). Yahoo closes are split-adjusted; with raw=True we undo that
    using Yahoo's own split events, so each historical price is what the share actually traded at."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}"
    r = S.get(url, params={"range": rng, "interval": interval, "events": "split"}, timeout=20)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    ts = res.get("timestamp") or []
    closes = res["indicators"]["quote"][0].get("close") or []
    splits = sorted((int(t), s["numerator"] / s["denominator"])
                    for t, s in (res.get("events", {}).get("splits") or {}).items() if s.get("denominator"))
    hist = {}
    for t, c in zip(ts, closes):
        if c is not None:
            f = 1.0
            if raw:
                for st, sf in splits:
                    if st > t:
                        f *= sf
            hist[dt.datetime.fromtimestamp(t + 19800, dt.timezone.utc).date().isoformat()] = float(c) * f  # IST date
    return float(res["meta"]["regularMarketPrice"]), hist


def mfapi(code, full=False):
    url = f"https://api.mfapi.in/mf/{code}" + ("" if full else "/latest")
    d = S.get(url, timeout=30).json()["data"]
    hist = {dt.datetime.strptime(x["date"], "%d-%m-%Y").date().isoformat(): float(x["nav"]) for x in d}
    latest = max(hist)
    return hist[latest], latest, hist


def coingecko(ids):
    r = S.get("https://api.coingecko.com/api/v3/simple/price",
              params={"ids": ",".join(ids), "vs_currencies": "inr"}, timeout=20)
    r.raise_for_status()
    return {k: v["inr"] for k, v in r.json().items()}


def ibja_gold_per_gram():
    h = S.get("https://ibjarates.com/", timeout=20).text
    m = re.search(r'id="GoldRatesCompare999"[^>]*>\s*([\d,]+)', h)
    return float(m.group(1).replace(",", "")) if m else None
