"""The API contract (docs/API.md), defined once (RULINGS C23).

Every endpoint's response is a pydantic model here. Contract tests validate real responses from a synthetic v3
database against these models (unknown fields are rejected, so drift fails a test), the server validates in test mode
(app.config["VALIDATE_RESPONSES"]), and the TypeScript types the UI imports are generated from them:

    .venv/bin/python -m finboard.api.schemas > frontend/src/api/types.gen.ts

Conventions: money is INR rupees as a number (integer paise where a field ends in _p); ratios are fractions
(0.25 = 25%); dates are YYYY-MM-DD, timestamps YYYY-MM-DDTHH:MM:SS; every dimension value is a Ref {key, label}
whose key is stable (account key, category/merchant id, instrument key) and is what filters and URLs carry.
"""
from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict

Num = float
OptNum = Optional[float]


class M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Ref(M):
    key: Optional[str]
    label: Optional[str]


class Period(M):
    from_: str                                     # JSON "from" (a Python keyword)
    to: str
    label: str
    months: int
    partial: bool


def _period_fix(data):
    """Rename `from` -> `from_` recursively for validation of Period objects."""
    if isinstance(data, dict):
        return {("from_" if k == "from" and "to" in data and "months" in data else k): _period_fix(v)
                for k, v in data.items()}
    if isinstance(data, list):
        return [_period_fix(v) for v in data]
    return data


Filters = Dict[str, Union[str, int]]


# ---------------------------------------------------------------- /api/version, /api/meta
class Feed(M):
    at: Optional[str]                              # last successful report, YYYY-MM-DDTHH:MM:SS; null = never
    age_seconds: OptNum
    expected_seconds: Num                          # the feed's own cadence
    lag: OptNum                                    # age / expected; null when never reported
    late: bool


class Version(M):
    ledger_version: Optional[str]
    feeds: Dict[str, Feed]
    oldest_feed: Optional[str]
    oldest_feed_at: Optional[str]
    generated: str


class TaxonomyGroup(M):
    group: str
    categories: List[str]
    essential: Optional[bool] = None


class Taxonomy(M):
    spend: List[TaxonomyGroup]
    income: List[TaxonomyGroup]
    other_kinds: List[Dict[str, str]]
    fallback: Dict[str, str]


class MetaAccount(M):
    key: str
    label: str
    account_type: str
    owner: Optional[str]
    first: str
    last: str
    rows: int


class MonthStatus(M):
    month: str
    rows: Optional[int] = None
    status: Literal["complete", "partial", "gaps", "missing", "before_data"]
    gaps: List[Ref]


class Meta(M):
    today: str
    taxonomy: Taxonomy
    rails: List[Ref]
    kinds: List[str]
    accounts: List[MetaAccount]
    months: List[MonthStatus]
    asset_classes: List[str]
    platforms: List[List[Optional[str]]]
    periods: List[str]
    settings: Dict[str, Any]


# ---------------------------------------------------------------- cash flow
class MonthRow(M):
    month: str
    income: Num
    gross_spend: Num
    refunds: Num
    received_back: Num
    family_in: Num
    spend: Num
    essential_spend: Num
    savings: Num
    savings_rate: OptNum
    invested: Num
    redeemed: Num
    net_invested: Num
    payroll_invested: Num
    unallocated: Num
    txn_count: int
    status: Literal["complete", "partial", "gaps", "missing", "before_data"]
    gaps: List[Ref]


class Totals(M):
    income: Num
    spend: Num
    refunds: Num
    received_back: Num
    family_in: Num
    savings: Num
    savings_rate: OptNum
    invested: Num
    redeemed: Num
    net_invested: Num
    payroll_invested: Num
    essential_spend: Num
    unallocated: Num
    months: int
    complete_months: int


class CompareTotals(M):
    mode: Literal["prev", "yoy"]
    period: Period
    totals: Totals


class SplitRow(M):
    month: str
    values: Dict[str, Num]


class Split(M):
    by: str
    keys: List[Ref]
    rows: List[SplitRow]


class Cashflow(M):
    period: Period
    filters: Filters
    series: List[MonthRow]
    totals: Totals
    compare: Optional[CompareTotals]
    split: Optional[Split]
    note: Optional[str]


# ---------------------------------------------------------------- trees (spending, income)
class CompareValue(M):
    value: Num
    delta: Num
    delta_pct: OptNum


class TreeNode(M):
    id: str
    level: str
    key: str
    label: Optional[str]
    value_p: int
    value: Num
    count: int
    share: OptNum
    share_total: OptNum
    filters: Filters
    compare: Optional[Dict[str, Optional[CompareValue]]] = None
    budget: OptNum = None
    budget_used: OptNum = None
    others: Optional[bool] = None
    excluded_keys: Optional[List[str]] = None
    children: Optional[List["TreeNode"]] = None


class Tree(M):
    period: Period
    levels: List[str]
    filters: Filters
    compare: Dict[str, Dict[str, Any]]
    tree: TreeNode


# ---------------------------------------------------------------- ledger
class Txn(M):
    id: int
    uid: Optional[str]
    ts: str
    amount: Num
    amount_p: int
    direction: Literal["debit", "credit"]
    kind: str
    currency: Optional[str]
    amount_orig: OptNum
    account: Ref
    account_type: str
    group: Ref
    category: Ref
    merchant: Ref
    rail: Ref
    origin: Optional[str]
    internal: bool
    link_kind: Optional[str]
    linked_txn_id: Optional[int]
    linked_trade_id: Optional[int]
    refunded: Num


class Facet(M):
    key: str
    label: Optional[str]
    n: int
    debit: Num
    credit: Num


class TxnList(M):
    rows: List[Txn]
    total: int
    debit: Num
    credit: Num
    filters: Filters
    limit: int
    offset: int
    facets: Optional[Dict[str, List[Facet]]] = None


class Source(M):
    role: str
    source_kind: Optional[str]
    channel: Optional[str]
    received: Optional[str]
    sender: Optional[str]
    subject: Optional[str]
    file_name: Optional[str]


class TxnDetail(M):
    txn: Txn
    sources: List[Source]


# ---------------------------------------------------------------- overview
class Metric(M):
    id: str
    label: str
    value: Any
    unit: Literal["inr", "ratio", "months"]
    formula: str
    inputs: Dict[str, Any]
    window: Optional[str]
    status: Optional[Literal["good", "warning", "critical"]]


class NetWorthSummary(M):
    value: Num
    investments: Num
    cash: Num
    card_outstanding: Num
    invested: Num
    gain: Num
    xirr: OptNum
    day_change: Num
    investments_30d_ago: OptNum
    investments_change_30d: OptNum
    contributions_30d: OptNum


class ThisMonth(M):
    month: str
    spend: Num
    income: Num
    invested: Num
    projected_spend: Num
    avg_spend: OptNum                              # "vs your usual" (budgets appear only when configured)
    avg_basis: Optional[str]
    days_elapsed: int
    days_in_month: int


class AllocationBrief(M):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    class_: str
    value: Num
    pct: Num
    target: OptNum
    drift: OptNum


class Mover(M):
    category: Ref
    this_month: Num
    avg_to_date: Num
    delta: Num
    filters: Filters


class Upcoming(M):
    date: str
    merchant: str
    amount: Num
    direction: str
    type: str
    stream: str


class Attention(M):
    level: Literal["critical", "serious", "warning", "info"]
    kind: str
    text: str
    amount: OptNum = None
    link: Dict[str, Any]


class Insight(M):
    level: str
    text: str


class Overview(M):
    asof: str
    period: Period
    net_worth: NetWorthSummary
    metrics: List[Metric]
    this_month: Optional[ThisMonth]
    series: List[MonthRow]
    allocation: List[AllocationBrief]
    movers: List[Mover]
    upcoming: List[Upcoming]
    attention: List[Attention]
    insights: List[Insight]


# ---------------------------------------------------------------- net worth and investments
class Perf(M):
    model_config = ConfigDict(extra="allow")     # nodes add level-specific fields (units, price, drift, ...)
    value: Num
    invested: OptNum = None
    gain: OptNum = None
    gain_pct: OptNum = None
    xirr: OptNum = None
    xirr_basis: Optional[str] = None
    annualised: Optional[bool] = None
    xirr_reliable: Optional[bool] = None


class NetworthNode(Perf):
    id: str
    level: str
    key: str
    label: str
    drill: Optional[Dict[str, Any]] = None
    children: Optional[List["NetworthNode"]] = None


class NetworthTree(NetworthNode):
    hidden_closed: int                             # zero-value closed items left out (include_closed=1 shows them)
    assets: Num
    liabilities: Num
    investments: Num
    cash: Num
    day_change: Num
    asof: str


class HistoryPoint(M):
    date: str
    value: Num
    invested: Num
    gain: Num
    classes: Dict[str, Num]
    cash: OptNum
    card_outstanding: OptNum
    net_worth: OptNum


class NetworthHistory(M):
    points: List[HistoryPoint]
    step: Literal["day", "week", "month"]
    materialized: bool
    classes: List[str]



# ---------------------------------------------------------------- /api/networth/moves
class MoveBuckets(M):                              # parts of the change since the baseline; they add up to it
    market: Num                                    # units held at the baseline x price change
    interest: Num                                  # EPF/NPS/PPF: accrual or a new statement value, net of money put in
    spending_income: Num                           # bank balances less card dues, net of money moved into investments
    back_dated: Num                                # data changes: older trades imported, corrected or removed since
    unexplained: Num                               # what none of the above accounts for


class MoveClass(M):
    class_: str
    value_then: Num
    value_now: Num
    change: Num
    market: Num
    new_trades: Num                                # money moved in (purchases dated after the baseline)
    back_dated: Num
    interest: Num                                  # EPF/NPS/PPF classes only
    unexplained: Num                               # other classes only


class MoveRow(M):
    instrument: Ref
    class_: Optional[str]
    platform: Optional[str]
    units_then: Num
    units_now: Num
    price_then: OptNum
    price_now: OptNum                              # null: held at cost (no price yet)
    value_then: OptNum
    value_now: Num
    market: Num
    new_trades: Num
    back_dated: Num                                # units changed with no in-window trade behind them, at today's price
    change: Num
    at_cost: bool                                  # valued at what was paid (e.g. a fund purchase awaiting units)


class MoveTransfer(M):                             # money moved between own accounts: not a gain or a loss
    amount: Num                                    # into investments (negative: out of them), dated after the baseline
    cash_change: Num                               # bank balances less card dues, as seen
    count: int                                     # purchases/sales behind `amount`
    at_cost: Num                                   # part of `amount` still held at cost
    classes: List[str]
    rows: List[MoveRow]


class Moves(M):
    available: bool                                # false before the first earlier daily snapshot exists
    base_date: Optional[str]                       # the day whose as-seen valuation is the baseline
    base_net_worth: OptNum
    net_worth: Num
    change: OptNum
    buckets: Optional[MoveBuckets]
    transfer: Optional[MoveTransfer]
    classes: List[MoveClass]
    rows: List[MoveRow]                            # holdings that moved, largest change first
    gainers: List[MoveRow]                         # by market move
    losers: List[MoveRow]
    note: Optional[str]


# ---------------------------------------------------------------- /api/networth/yearly
class YearRow(M):
    label: str                                     # "2025" (calendar) or "FY 2025-26"
    start: str                                     # first day of the period (or of the data)
    end: str                                       # last day of the period, or the latest day when partial
    partial: bool                                  # the current period, so far
    start_value: Num                               # investments the day before `start` (0 before the first trade)
    money_added: Num                               # purchases less sales in the period
    growth: Num                                    # end_value - start_value - money_added
    growth_pct: OptNum                             # growth / (start_value + money_added / 2)
    end_value: Num
    classes: Dict[str, Num]                        # investments by asset class at `end`


class Yearly(M):
    basis: Literal["calendar", "fy"]
    rows: List[YearRow]                            # oldest first
    note: str


class ReturnRow(Perf):
    key: str
    label: str
    share: OptNum


class Returns(M):
    group_by: Literal["class", "platform", "instrument"]
    rows: List[ReturnRow]
    hidden_closed: int
    total: Dict[str, Any]


class Lot(M):
    date: str
    units: Num
    cost: Num
    platform: Optional[str] = None                 # the lot's account, for an instrument held through several
    cost_per_unit: OptNum
    value: OptNum
    gain: OptNum
    held_days: int
    term: Optional[Literal["long", "short"]]
    days_to_long_term: Optional[int]


class Realized(M):
    sell_date: str
    buy_date: str
    units: Num
    cost: Num
    proceeds: Num
    gain: Num
    term: Literal["long", "short"]


class TradeRow(M):
    id: int
    uid: Optional[str]
    date: str
    type: str
    units: Num
    price: OptNum
    amount: Num
    instrument: Ref
    asset_class: str
    platform: Ref
    origin: str
    estimated: bool
    funded_by_txn_id: Optional[int]


class PricePoint(M):
    date: str
    price: Num


class Holding(M):
    key: str
    label: str
    model_config = ConfigDict(extra="forbid", protected_namespaces=())
    class_: Optional[str] = None
    holding: Optional[Dict[str, Any]]
    lots: List[Lot]
    realized: List[Realized]
    long_term_after_days: Optional[int]
    trades: List[TradeRow]
    prices: List[PricePoint]


class ContributionRow(M):
    month: str
    contributed: Num
    withdrawn: Num
    net_contribution: Num
    cumulative_contribution: Num
    value: Num
    cost_basis: Num
    market_gain: Num
    unrealised_gain: Num


class Contributions(M):
    period: Period
    materialized: bool
    rows: List[ContributionRow]
    total: Dict[str, Num]


class SipMonth(M):
    month: str
    amount: Num


class SipRow(M):
    key: str
    label: str
    class_: Optional[str] = None
    platform: Ref
    status: Literal["active", "paused", "stopped"]
    first: str
    last: str
    count: int
    monthly_amount: Num
    total: Num
    months_expected_12m: int
    months_hit_12m: int
    consistency_12m: OptNum
    missed_months_12m: List[str]
    step_up: OptNum
    calendar_12m: List[SipMonth]


class Sips(M):
    rows: List[SipRow]
    active: int
    monthly_commitment: Num
    consistency_12m: OptNum


class AllocationRow(M):
    class_: str
    value: Num
    pct: Num
    target: OptNum
    drift: OptNum
    off_target: bool
    rebalance_amount: OptNum


class Allocation(M):
    total: Num
    band: Num
    rows: List[AllocationRow]
    targets_sum: Num
    has_targets: bool                              # false: show the actual mix only (no ticks, drift or rebalancing)
    untargeted: List[str]
    max_drift: OptNum


class BenchmarkRow(M):
    class_: str
    value: Num
    xirr: OptNum
    benchmark_value: OptNum                        # what the same flows would be worth in the index fund
    benchmark_xirr: OptNum
    since: str


class Benchmark(M):
    available: bool                                # false until the price job has fetched the index fund's history
    name: Optional[str] = None
    as_of: Optional[str] = None
    rows: List[BenchmarkRow] = []
    total: Optional[BenchmarkRow] = None


class TaxInvestor(M):
    investor: Optional[str]                        # null = the user; else the family member whose holdings these are
    tax: Num
    exemption_left: Num
    harvestable: Num
    lt: Num
    st: Num


class Tax(M):
    fy: str
    realized: List[Dict[str, Any]]
    tax_if_sold_today: Num
    by_investor: List[TaxInvestor]
    ltcg_exemption_left: Num
    unrealised: Dict[str, Num]
    harvestable_ltcg: Num
    harvest_candidates: List[Dict[str, Any]]
    loss_candidates: List[Dict[str, Any]]
    turning_long_term: List[Dict[str, Any]]


# ---------------------------------------------------------------- recurring, accounts, liabilities, review, system
class Stream(M):
    key: str
    merchant: str
    merchant_id: Optional[int]
    direction: Literal["debit", "credit"]
    type: str
    category: Ref
    category_id: Optional[int]
    group: str
    account: Ref
    account_id: Optional[int]
    rail: str
    period: str
    period_days: Num
    amount: Num
    amount_p: int
    last_amount: Num
    last_amount_p: int
    amount_change: Num
    count: int
    first: str
    last: str
    next: Optional[str]
    status: Literal["active", "late", "stopped"]
    monthly_equiv: Num
    annual: Num
    txn_uids: List[str]
    filters: Filters


class Recurring(M):
    streams: List[Stream]
    summary: Dict[str, Any]
    materialized: bool
    upcoming: List[Upcoming]


class Account(M):
    model_config = ConfigDict(extra="forbid")
    account_id: int
    account_key: Optional[str]
    account: str
    account_type: Literal["bank", "card"]
    owner: Optional[str]
    balance: Num
    as_of: str
    ts: str
    days_since_update: int
    stale: bool
    anchor: Optional[Dict[str, Any]] = None
    statement_due: OptNum = None
    billed: OptNum = None
    unbilled: OptNum = None
    statement_date: Optional[str] = None
    due_date: Optional[str] = None
    min_due: OptNum = None
    credit_limit: OptNum = None
    paid: OptNum = None
    paid_from: Optional[str] = None
    cycle_status: Optional[str] = None


class Accounts(M):
    accounts: List[Account]
    hidden_closed: int
    totals: Dict[str, Num]


class Card(Account):
    outstanding: Num
    due_date_estimated: bool
    days_to_due: Optional[int]
    overdue_risk: bool
    limit: OptNum
    utilisation: OptNum


class Loan(M):
    key: str
    name: str
    emi: Num
    period: str
    next: Optional[str]
    status: str
    since: str
    payments: int
    account: Ref


class Liabilities(M):
    cards: List[Card]
    loans: List[Loan]
    hidden_closed: int
    totals: Dict[str, Any]


class ReviewRow(M):
    merchant: Ref
    category: Ref
    amount: Num
    count: int
    months: int
    rails: List[str]
    last: str
    share_of_spend: OptNum
    cumulative_share_of_unclassified: OptNum
    suggested_rule: Dict[str, str]
    filters: Filters


class Review(M):
    period: Period
    spend: Num
    unclassified: Num
    categorised_share: OptNum
    merchants: int
    rows: List[ReviewRow]
    how_to_fix: str


class UnparsedFormat(M):
    """One wording no parser understood, masked (core/redact.py): digits as 9, names/emails/UPI ids/PANs as <...>."""
    channel: str
    sender: str
    subject: str
    reason: Optional[str]
    sample: str
    count: int
    first: Optional[str]
    last: Optional[str]


class VerifyCheck(M):
    """One check against an independent source; `failed` counts its exceptions, `pass` says whether it holds overall."""
    model_config = ConfigDict(extra="allow")
    name: str
    description: str
    kind: str
    pass_: bool                                    # JSON "pass" (a Python keyword)
    passed: int
    failed: int
    skipped: int
    failures: List[Dict[str, Any]]


class Verify(M):
    model_config = ConfigDict(extra="allow")
    checks: List[VerifyCheck]
    passed: int
    failed: int


class Reconciled(M):
    """Units on the latest depository/registrar statement against the ledger's."""
    model_config = ConfigDict(extra="allow")
    instrument_key: str
    instrument: str
    platform: Optional[str]
    scope: str
    as_of: str
    source_units: Num
    ledger_units: Num
    ok: bool


class DocumentRow(M):
    kind: str
    date_from: Optional[str]
    date_to: Optional[str]
    docs: int
    rows: int


class System(M):
    jobs: List[Dict[str, Any]]
    unparsed: List[Dict[str, Any]]
    unparsed_formats: List[UnparsedFormat]
    unparsed_count: int
    unparsed_recent: int                           # of those, received in the last 90 days
    coverage: List[Dict[str, Any]]
    documents: List[DocumentRow]
    link_coverage: List[Dict[str, Any]]
    kind_violations: List[Dict[str, Any]]
    reconciliation: List[Reconciled]
    verify: Optional[Verify]
    months: List[MonthStatus]
    feeds: Dict[str, Feed]
    latest_price_date: Optional[str]
    sms_cursor_reset: Optional[str]
    ledger: Dict[str, Any]
    generated: str


class GoalItem(M):
    key: str
    label: str
    value: Num
    locked: Optional[bool] = None
    reason: Optional[str] = None


class Assumption(M):
    key: str
    label: str
    value: Any
    unit: str
    source: Literal["config", "default"]
    config_path: str
    explanation: str


class ProjectionPoint(M):
    year: int
    corpus_today: Num
    corpus_nominal: Num
    target_today: Num
    target_nominal: Num


class GoalWindow(M):
    from_: str
    to: str
    months: int


class FireGoalSetup(M):
    configured: Literal[False]
    setup: Dict[str, Any]                          # {config_path, snippet, explanation}


class FireGoal(M):
    configured: Literal[True]
    monthly_passive_income: Num
    swr: Num
    inflation: Num
    real_return: Num
    target_corpus_today: Num
    target_corpus_future: OptNum
    investable_now: Num
    breakdown: Dict[str, List[GoalItem]]
    progress: OptNum
    trailing_12m_net_investing: Num
    window: Optional[GoalWindow]
    years_to_fi: OptNum
    fi_date: Optional[str]
    target_year: Optional[int]
    target_age: Optional[int]
    required_monthly_investment: OptNum
    projection: List[ProjectionPoint]
    assumptions: List[Assumption]
    formulas: Dict[str, str]


class RuleResult(M):
    ok: bool
    rule: Dict[str, str]
    group: str
    new_category: bool
    sample_matches: int
    resolved: bool
    resolve_requested_at: str
    ledger_version: Optional[str]
    poll: str


class SetupStep(M):
    key: Literal["welcome", "gmail", "identity", "sms", "profile", "statements", "sync"]
    done: bool
    optional: bool


class GmailState(M):
    connected: bool                                # every configured address has an app password in the Keychain
    addresses: List[str]
    last_error: Optional[str]


class IdentityState(M):                            # presence only: secrets are never returned
    pan: bool
    name: bool
    dob: bool
    pran: bool


class SmsState(M):
    forwarding_seen: bool                          # at least one SMS captured
    full_disk_access: bool                         # the server process can read the Messages database
    python_path: str                               # the binary to grant Full Disk Access to
    last_checked: str


class ProfileState(M):
    self_names: List[str]
    employer: Optional[str]
    family_accounts: List[str]
    fire_monthly_income: OptNum


class StatementField(M):
    label: str
    value: str


class StatementStep(M):
    key: str
    label: str
    why: str
    link: str
    fields: List[StatementField]
    requested: bool
    received: bool


class SyncState(M):
    state: Literal["idle", "running", "done", "error"]
    phase: Optional[str]
    progress: Num                                  # 0..1
    messages: int
    transactions: int
    started_at: Optional[str]
    error: Optional[str]


class SetupState(M):
    first_run: bool
    demo: bool                                     # a fictional person's database (python -m finboard demo)
    steps: List[SetupStep]
    gmail: GmailState
    identity: IdentityState
    sms: SmsState
    profile: ProfileState
    statements: List[StatementStep]
    sync: SyncState


class SetupGmailResult(M):
    ok: bool
    address: str
    error: Optional[str]


class SetupIdentityResult(M):
    ok: bool
    stored: List[str]
    error: Optional[str]


class SetupOk(M):
    ok: bool


class Error(M):
    error: str
    missing: Optional[List[str]] = None
    hint: Optional[str] = None


MODELS = {m.__name__: m for m in (Version, Meta, Overview, NetworthTree, NetworthHistory, Moves, Yearly, Cashflow, Tree, TxnList,
                                  TxnDetail, Returns, Holding, Contributions, Sips, Allocation, Tax, Benchmark, Recurring,
                                  Accounts, Liabilities, Review, System, FireGoal, FireGoalSetup, RuleResult, SetupState,
                                  SmsState, SetupGmailResult, SetupIdentityResult, SetupOk, Error)}
for _m in list(MODELS.values()) + [TreeNode, NetworthNode]:
    _m.model_rebuild()

# Python keywords / reserved names used as JSON keys
ALIASES = {"class": "class_", "pass": "pass_"}


def _alias(data):
    if isinstance(data, dict):
        return {ALIASES.get(k, k): _alias(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_alias(v) for v in data]
    return data


def validate(name, data):
    """Raise pydantic.ValidationError when `data` (already JSON-clean) breaks the contract for model `name`."""
    MODELS[name].model_validate(_alias(_period_fix(data)))


# ---------------------------------------------------------------- TypeScript generation
def _ts_type(s, defs):
    if "$ref" in s:
        return s["$ref"].split("/")[-1]
    if "anyOf" in s:
        return " | ".join(dict.fromkeys(_ts_type(x, defs) for x in s["anyOf"]))
    if "const" in s:
        import json
        return json.dumps(s["const"])
    if "enum" in s:
        return " | ".join(f'"{v}"' for v in s["enum"])
    t = s.get("type")
    if t in ("number", "integer"):
        return "number"
    if t == "string":
        return "string"
    if t == "boolean":
        return "boolean"
    if t == "null":
        return "null"
    if t == "array":
        inner = _ts_type(s.get("items", {}), defs)
        return f"({inner})[]" if "|" in inner else f"{inner}[]"
    if t == "object":
        ap = s.get("additionalProperties")
        if isinstance(ap, dict):
            return f"Record<string, {_ts_type(ap, defs)}>"
        return "Record<string, unknown>"
    return "unknown"


def _ts_key(k):
    k = {"class_": "class", "from_": "from", "pass_": "pass"}.get(k, k)
    return k


def typescript():
    """TypeScript interfaces for every response model (frontend/src/api/types.gen.ts)."""
    from pydantic.json_schema import models_json_schema
    _, top = models_json_schema([(m, "validation") for m in MODELS.values()], ref_template="#/$defs/{model}")
    defs = top["$defs"]
    out = ["// GENERATED by `python -m finboard.api.schemas` from backend/finboard/api/schemas.py. Do not edit.",
           "// The API contract: docs/API.md. Money in INR rupees (fields ending _p: integer paise).", ""]
    for name in sorted(defs):
        d = defs[name]
        if d.get("type") != "object":
            out.append(f"export type {name} = {_ts_type(d, defs)};\n")
            continue
        req = set(d.get("required", []))
        out.append(f"export interface {name} {{")
        for k, v in d.get("properties", {}).items():
            opt = "" if k in req else "?"
            out.append(f"  {_ts_key(k)}{opt}: {_ts_type(v, defs)};")
        if d.get("additionalProperties") is not False and name in ("Perf", "NetworthNode", "NetworthTree", "ReturnRow"):
            out.append("  [extra: string]: unknown;")
        out.append("}\n")
    return "\n".join(out)


if __name__ == "__main__":
    print(typescript())
