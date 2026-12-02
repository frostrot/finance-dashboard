"""POST /api/rules/category: turn an uncategorised merchant into a config.json category rule (RULINGS N6).

Body (JSON): {"pattern": "<regex>"} or {"merchant_id": <id>}, plus "category" and optionally "group".
The rule is the existing config format {"kind", "category", "pattern"}, appended to config.json `category_rules`.

Safety (the first write endpoint; request-level checks live in server.guard: Host, JSON content type, same Origin):
  * the category must exist in the taxonomy, or `group` must name an existing group (the new category is then added
    to config analytics.spend_groups / income_groups under it)
  * the pattern is at most 120 characters, compiles, has no nested quantifiers or backreferences (catastrophic
    backtracking), and must run over up to 2,000 real merchant strings within 50 ms
  * config.json is written atomically (temp file + os.replace) after a timestamped backup in data/backups/
  * the resolve that re-applies categories is requested, not run: state k='resolve_requested' is set and the watcher
    resolves under the pipeline lock (coalesced). The response says resolved=false and gives the version to poll.
"""
import datetime as dt
import json
import os
import re
import tempfile
import time

from ..analytics.taxonomy import Taxonomy, rule_pattern, settings
from ..core import config as core_config

MAX_PATTERN = 120
BUDGET_S = 0.05
_NESTED = re.compile(r"\((?:[^()\\]|\\.)*[+*}](?:[^()\\]|\\.)*\)\s*[+*{?]")   # (a+)+ , (a*)* , (x{2,})+ ...
_BACKREF = re.compile(r"\\[1-9]|\(\?P=")


class RuleError(ValueError):
    pass


def check_pattern(pattern, samples):
    if not isinstance(pattern, str) or not pattern.strip():
        raise RuleError("`pattern` must be a non-empty string")
    if len(pattern) > MAX_PATTERN:
        raise RuleError(f"`pattern` is longer than {MAX_PATTERN} characters")
    if _NESTED.search(pattern) or _BACKREF.search(pattern):
        raise RuleError("`pattern` has nested quantifiers or backreferences (catastrophic backtracking risk)")
    try:
        rx = re.compile(pattern, re.I)
    except re.error as e:
        raise RuleError(f"`pattern` is not a valid regex: {e}")
    t0 = time.perf_counter()
    hits = 0
    for s in samples[:2000]:
        if rx.search(s or ""):
            hits += 1
        if time.perf_counter() - t0 > BUDGET_S:
            raise RuleError("`pattern` is too slow on real merchant strings")
    return hits


def _kind_for(tax, category, group):
    s = tax.s
    for g, cats in s["spend_groups"].items():
        if category in cats:
            return "spend", g, False
    for g, cats in s["income_groups"].items():
        if category in cats:
            return "income", g, False
    if group in s["spend_groups"]:
        return "spend", group, True
    if group in s["income_groups"]:
        return "income", group, True
    raise RuleError("unknown `category`; give an existing category, or a `group` to create it in")


def write_config(cfg):
    """Atomic write with a timestamped backup next to the data (data/backups/config-YYYYMMDD-HHMMSS.json)."""
    path = core_config.CONFIG
    backups = path.parent / "data" / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    if path.exists():
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        (backups / f"config-{stamp}.json").write_text(path.read_text())
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def add_category_rule(con, body):
    if not isinstance(body, dict):
        raise RuleError("body must be a JSON object")
    category = body.get("category")
    if not isinstance(category, str) or not category.strip() or len(category) > 60:
        raise RuleError("`category` is required (at most 60 characters)")
    tax = Taxonomy(settings())
    kind, group, new_category = _kind_for(tax, category.strip(), body.get("group"))
    samples = [r[0] for r in con.execute("SELECT DISTINCT merchant FROM v_ledger WHERE merchant IS NOT NULL LIMIT 2000")]
    if body.get("merchant_id") is not None:
        try:
            mid = int(body["merchant_id"])
        except (TypeError, ValueError):
            raise RuleError("`merchant_id` must be an integer")
        r = con.execute("SELECT merchant FROM v_ledger WHERE merchant_id = ? LIMIT 1", (mid,)).fetchone()
        if not r or not r[0]:
            raise RuleError("unknown `merchant_id`")
        pattern = rule_pattern(r[0])
    else:
        pattern = body.get("pattern")
    hits = check_pattern(pattern, samples)
    rule = {"kind": kind, "category": category.strip(), "pattern": pattern}
    cfg = json.loads(core_config.CONFIG.read_text()) if core_config.CONFIG.exists() else {}
    rules = cfg.setdefault("category_rules", [])
    if rule not in rules:
        rules.insert(0, rule)                        # user rules are checked first; the newest wins
    if new_category:
        key = "spend_groups" if kind == "spend" else "income_groups"
        groups = cfg.setdefault("analytics", {}).setdefault(key, {})
        groups.setdefault(group, [])
        if rule["category"] not in groups[group]:
            groups[group].append(rule["category"])
    write_config(cfg)
    now = dt.datetime.now().isoformat(timespec="seconds")
    con.execute("INSERT INTO state(k, v) VALUES('resolve_requested', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (now,))
    con.commit()
    v = con.execute("SELECT v FROM state WHERE k='ledger_version'").fetchone()
    return {"ok": True, "rule": rule, "group": group, "new_category": new_category, "sample_matches": hits,
            "resolved": False, "resolve_requested_at": now, "ledger_version": v[0] if v else None, "poll": "/api/version"}
