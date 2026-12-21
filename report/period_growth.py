"""Period growth from dated share counts and balances at one set of market marks.

Baseline providers reprice their securities and foreign-currency claims before
these calculations. Financing flows are never added to a balance snapshot.
"""

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from math import isclose, isfinite

from .calculations import comparable_share_counts, net_treasury_nav
from .current_prices import load_current_prices
from .historical_claims import ECB_USD_PER_EUR, strategy_claim_components
from .models import Report, Snapshot
from .dated_baselines import baseline_dates, dated_baseline


PERIODS = ("QTD", "YTD")


@dataclass(frozen=True)
class PeriodGrowth:
    btc_per_share_growth_pct: float | None
    nav_per_share_growth_pct: float | None
    nav_not_meaningful: bool = False
    # Set when the period starts from the last weekly balance before the
    # quarter/year end instead of an exact quarter-end record.
    baseline_date: str | None = None
    # True when the baseline NAV uses the BTC price and EUR/USD of its own date
    # (price in time) instead of the current marks used for both endpoints.
    dated_prices: bool = False


def _finite(value) -> bool:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def _per_share(value, shares) -> float | None:
    if not _finite(value) or not _finite(shares) or shares <= 0:
        return None
    result = value / shares
    return result if _finite(result) else None


def _growth(current, baseline) -> float | None:
    if not _finite(current) or not _finite(baseline) or baseline <= 0:
        return None
    result = (current / baseline - 1) * 100
    return result if _finite(result) else None


def calculate_period_growth(current: Snapshot, baselines: dict[str, Snapshot | None],
                            current_btc_price: float | None,
                            dated: dict[str, tuple[float, Snapshot]] | None = None) -> dict[str, PeriodGrowth]:
    """Compare BTC/share and NAV/share without rounding either result.

    Without ``dated`` all snapshots must already use the same current security
    and FX marks (constant prices). ``dated`` maps a period to (BTC price,
    snapshot repriced at the baseline date's own marks): that period's baseline
    NAV then uses the prices of its date, so NAV growth includes the market move.
    BTC/share is unaffected. Missing inputs yield None. Nonpositive NAV is
    independently identified so presentation can show N/M instead of implying
    an ordinary growth rate.
    """
    dated = dated or {}
    if set(baselines) - set(PERIODS):
        raise ValueError("Period baselines must use QTD and/or YTD keys")
    current_nav = net_treasury_nav(current, current_btc_price)
    result = {}
    for period in PERIODS:
        baseline = baselines.get(period)
        if baseline is None:
            result[period] = PeriodGrowth(None, None)
            continue
        # Diluted on both dates when both carry it (Strive), else basic.
        current_shares, baseline_shares = comparable_share_counts(current, baseline)
        current_btc = (_per_share(current.btc_holdings, current_shares)
                       if _finite(current.btc_holdings) and current.btc_holdings >= 0 else None)
        current_nav_per_share = _per_share(current_nav, current_shares)
        baseline_btc = (_per_share(baseline.btc_holdings, baseline_shares)
                        if _finite(baseline.btc_holdings) and baseline.btc_holdings >= 0 else None)
        if period in dated:
            dated_btc, dated_snapshot = dated[period]
            if dated_snapshot.effective_common_shares != baseline.effective_common_shares:
                raise ValueError("A dated-price baseline must be the same balance as its period baseline")
            baseline_nav = net_treasury_nav(dated_snapshot, dated_btc)
        else:
            baseline_nav = net_treasury_nav(baseline, current_btc_price)
        baseline_nav_per_share = _per_share(baseline_nav, baseline_shares)
        not_meaningful = ((_finite(current_nav) and current_nav <= 0)
                          or (_finite(baseline_nav) and baseline_nav <= 0))
        result[period] = PeriodGrowth(
            btc_per_share_growth_pct=_growth(current_btc, baseline_btc),
            nav_per_share_growth_pct=None if not_meaningful else _growth(current_nav_per_share, baseline_nav_per_share),
            nav_not_meaningful=not_meaningful,
            dated_prices=period in dated,
        )
    return result


def _strategy_baselines(btc_price, eurusd):
    from .strategy_period_baselines import strategy_period_baselines
    return strategy_period_baselines(btc_price, eurusd)


def _strategy_dated_ytd_2025():
    """Dec 31, 2025 at that date's marks: the 10-K's year-end BTC price and the ECB rate."""
    from .strategy_period_baselines import STRATEGY_DEC_31_2025_MARKS, strategy_period_baselines
    marks = STRATEGY_DEC_31_2025_MARKS
    return marks["BTC-USD"], strategy_period_baselines(None, marks["EURUSD=X"])["YTD"]


def _strive_dated_ytd_2025():
    """Strive's Dec 31, 2025 balance at that date's BTC price. It held no STRC then, so no STRC
    price is needed; the BTC mark is the same Coinbase year-end price Strategy's 10-K reports."""
    from .strategy_period_baselines import STRATEGY_DEC_31_2025_MARKS
    return STRATEGY_DEC_31_2025_MARKS["BTC-USD"], _strive_baselines(None)["YTD"]


DATED_YTD_2025 = {"MSTR": _strategy_dated_ytd_2025, "ASST": _strive_dated_ytd_2025}

# Price-in-time NAV growth applies to these issuers on the live editions (owner's decisions,
# Dec 14 and Dec 21, 2026); the archived 2026-08-31 and current-prices editions keep their
# constant-price results.
DATED_PRICE_TICKERS = ("MSTR", "ASST")


def _strive_baselines(strc_price):
    from .strive_period_baselines import strive_period_baselines
    return strive_period_baselines(strc_price)


def _quote_price(prices: dict, symbol: str) -> float:
    try:
        quote = prices["quotes"][symbol]
        value = quote["price"]
        if quote["symbol"] != symbol or not _finite(value) or value <= 0:
            raise ValueError(f"Invalid {symbol} period-comparison price")
    except (KeyError, TypeError) as exc:
        raise ValueError(f"Missing {symbol} period-comparison price") from exc
    return value


def _market_marks(report: Report, prices: dict | None) -> tuple[float, float]:
    companies = {company.ticker: company for company in report.companies}
    if report.edition_id == "live-prices":
        if prices is None or not report.valuation_marks:
            raise ValueError("Live period growth requires the report's exact market marks")
        marks = dict(report.valuation_marks)
        for symbol in ("BTC-USD", "STRC", "EURUSD=X"):
            actual = _quote_price(prices, symbol)
            if symbol not in marks or not isclose(actual, marks[symbol], rel_tol=1e-12):
                raise ValueError("Period growth prices do not match the live report")
        if report.current_btc_price != marks["BTC-USD"]:
            raise ValueError("Live BTC price does not match its valuation marks")
        return marks["EURUSD=X"], marks["STRC"]
    if report.edition_id == "current-prices":
        prices = load_current_prices() if prices is None else prices
        if prices is None:
            raise ValueError("Current period growth requires the report's saved price snapshot")
        btc = _quote_price(prices, "BTC-USD")
        strc = _quote_price(prices, "STRC")
        fx = _quote_price(prices, "EURUSD=X")
        expected_claims = float(sum(row["estimated_claims_usd"] for row in
                                    strategy_claim_components("current", usd_per_eur=Decimal(str(fx))).values()))
        comparisons = (
            (report.current_btc_price, btc),
            (companies["ASST"].current.marketable_securities, 505_000 * strc),
            (companies["MSTR"].current.preferred_claims, expected_claims),
        )
        if any(not _finite(actual) or not isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-5)
               for actual, expected in comparisons):
            raise ValueError("Period growth prices do not match the report snapshot; rebuild from the same quotes")
        return fx, strc
    if report.edition_id == "2026-08-31":
        # Match the historical report's rounded fair-value mark exactly.
        strc = companies["ASST"].current.marketable_securities / 505_000
        return float(ECB_USD_PER_EUR["current"]), strc
    raise ValueError("No verified period baselines are configured for this report edition")


def get_period_growth(report: Report, prices: dict | None = None) -> dict[str, dict[str, PeriodGrowth]]:
    """Use actual June30/Dec31 baseline providers for the supported dated reports.

    Current mode accepts the same complete price snapshot used to build the
    report. Historical mode retains its historical marks. This function never
    fetches quotes and never mixes real baselines into an illustrative report.
    """
    if report.illustrative:
        return {}
    fx, strc = _market_marks(report, prices)
    baselines = {"MSTR": _strategy_baselines(report.current_btc_price, fx),
                 "ASST": _strive_baselines(strc)}
    result = {}
    for company in report.companies:
        applicable = dict(baselines[company.ticker])
        rolled = {}
        use_dated = report.edition_id == "live-prices" and company.ticker in DATED_PRICE_TICKERS
        dated = {}
        if company.balance_date:
            measurement = date.fromisoformat(company.balance_date)
            if measurement.year != 2026:
                applicable["YTD"] = None
            if not date(2026, 7, 1) <= measurement <= date(2026, 9, 30):
                applicable["QTD"] = None
            # Exact dated records extend the reviewed historical providers.
            # Otherwise each new quarter/year starts from the last reconciled
            # weekly balance on or before its prior period end (live editions).
            # Entries are (period, end, day, snapshot[, (BTC price, snapshot at the day's marks)]).
            automatic = {entry[0]: (entry[1], entry[2], entry[3], entry[4] if len(entry) > 4 else None)
                         for entry in company.period_baselines}
            for period, balance_date in baseline_dates(measurement).items():
                saved = dated_baseline(company.ticker, balance_date, fx, strc)
                if saved is not None:
                    applicable[period] = saved
                elif applicable.get(period) is None and automatic.get(period, (None,))[0] == balance_date:
                    applicable[period] = automatic[period][2]
                    rolled[period] = automatic[period][1]
                    if use_dated and automatic[period][3] is not None:
                        dated[period] = automatic[period][3]
        # The reviewed Dec 31, 2025 provider has dated marks; an exact record in
        # data/period-baselines.json does not yet, so it stays at constant prices.
        if (use_dated and applicable.get("YTD") is not None
                and applicable["YTD"] is baselines[company.ticker]["YTD"]):
            dated["YTD"] = DATED_YTD_2025[company.ticker]()
        growth = calculate_period_growth(company.current, applicable, report.current_btc_price, dated)
        result[company.ticker] = {period: replace(value, baseline_date=rolled.get(period))
                                  for period, value in growth.items()}
    return result
