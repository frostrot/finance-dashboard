"""Message -> structured records. Each parser returns a list of dicts with a "kind", or [] (-> the unparsed queue).

    common.py        amounts, dates, counterparties, network references (UPI/IMPS RRN, NEFT/RTGS UTR)
    institutions.py  bank and broker name maps; your own accounts (config "primary_accounts")
    banking.py       bank and card alerts (parse_alert)
    investing.py     demat, mutual fund, NPS, EPF, crypto and broker messages (parse_invest)
    categories.py    spending categories (categorize)

To support a new institution, add its wording to the matching module plus a synthetic test in backend/tests.
"""
from .common import *  # noqa: F401,F403
from .common import _RRN, _UTR  # noqa: F401
from .institutions import *  # noqa: F401,F403
from .institutions import _primary  # noqa: F401
from .banking import *  # noqa: F401,F403
from .banking import _AMT_DIR, _CARD_SPEND, _INFO  # noqa: F401
from .investing import *  # noqa: F401,F403
from .categories import *  # noqa: F401,F403
