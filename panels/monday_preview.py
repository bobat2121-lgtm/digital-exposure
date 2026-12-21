"""Monday: "The Accretion Ledger." built on the live Monday report.

All base values (NAV, capital, shares, sats, growth) come unchanged from the
production ``ReportView``. This module adds USD/dividend coverage read against
each company's own target, a clear split between capital raised through the
ATMs and cash drawn from (or added to) balances, where the money went (bitcoin
versus dividends), each issuer's own amplification ratio, a same-window
multi-week growth column for both companies and Strive's warrant tag. The
funding block has three layouts (``VARIANTS``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from PIL import Image, ImageColor

from report import live_report as lr
from report.calculations import (btc_value, calculate_company, comparable_share_counts, liquid_assets, mnavs,
                                net_treasury_nav, per_share_count, preferred_activity_capital)
from report.models import Report
from report.presentation import build_report_view
from report.view_types import CompanyView, ReportView

from .draw import ASSETS, T_BIG, T_BODY, T_HERO, T_LABEL, T_MIN, T_VALUE, Canvas, cap_height, cap_middle, fontset, mix, width
from .extras import strategy_weeks
from . import themes

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "data" / "preview-config.json"
ET = ZoneInfo("America/New_York")

WIDTH, HEIGHT = 1440, 1884  # within X's 3:4
MARGIN, GAP = 40, 24
PANEL = (WIDTH - 2 * MARGIN - GAP) // 2
INSET = 30
CARD_TOP = 236
TITLE = ("The ", "Accretion", " Ledger")
SUBTITLE_MIDDLE = (themes.TITLE_FOOT + CARD_TOP) / 2  # BTC price and price time, between the title and the cards


@dataclass(frozen=True)
class CompanyExtras:
    ticker: str
    amplification_pct: float | None = None      # (preferred notional + debt) ÷ BTC value, in % (Strive's ratio)
    amplification_change_pp: float | None = None
    amplification_x: float | None = None        # in ×, each issuer's own formula (see build_preview); Strategy's is shown
    amplification_change_x: float | None = None
    amplification_source: str = ""
    preferred_pct: float | None = None
    debt_pct: float | None = None
    net_leverage_pct: float | None = None
    raised: float | None = None
    common_capital: float | None = None
    preferred_capital: float | None = None
    preferred_note: str = ""
    # Gross pieces of the net capital above: money in (sold) and money out (bought back).
    common_in: float | None = None
    common_out: float | None = None
    preferred_in: float | None = None
    preferred_out: float | None = None
    preferred_by_series: tuple = ()            # (series, money in, money out), including confirmed zeroes
    preferred_bought_back: tuple = ()           # the preferred series repurchased this week
    btc_bought: float | None = None
    btc_held: float | None = None
    liquid_balance: float | None = None
    liquid_change: float | None = None
    liquid_detail: str = ""
    net_funding: float | None = None
    btc_cost: float | None = None               # the week's bitcoin purchases (− sale proceeds)
    btc_cost_source: str = ""
    reported_btc_purchase_price: float | None = None
    dividends: float | None = None              # the rest of the week's funding: dividends, interest, fees
    residual_label: str = "Dividends"           # display name; calculation notes retain funding limitations
    balance_source: str = "SEC 8-K"
    stated_dividends: float | None = None       # Strategy's 8-K figure for dividends and interest, if given
    dividends_stated: bool = False              # Dividends is that 8-K figure (within the Reserve's $0.01B rounding)
    reserve_months: float | None = None
    target_months: float | None = None
    target_kind: str = ""
    coverage_years: float | None = None
    breakeven_pct: float | None = None
    coverage_source: str = ""
    window: dict = field(default_factory=dict)
    warrants: dict | None = None
    cost_basis: float | None = None             # aggregate BTC purchase cost, fees included
    average_cost: float | None = None
    cost_source: str = ""
    filing_url: str | None = None               # the week's 8-K
    # mNAV, as the issuers define it (see report.calculations.mnavs): EV ÷ BTC NAV and market cap ÷ BTC NAV.
    ev_mnav: float | None = None
    simple_mnav: float | None = None
    mnav_source: str = ""


@dataclass(frozen=True)
class MondayPreview:
    report: Report
    view: ReportView
    extras: dict
    kicker: str
    subtitle: str
    notes: tuple = field(default_factory=tuple)
    period: str = ""
    price_labels: dict = field(default_factory=dict)   # ticker -> "pre-market 8:11 AM ET" / "11:02 AM ET" / "close Fri Sep 25"
    price_stamp: str = ""                             # the image's price time, e.g. "Pre-market 8:11 AM ET · Mon Sep 28"


def _price_stamp(quotes: dict) -> tuple[dict, str]:
    """Per-company labels and one stamp for the header: the session and time of MSTR's and
    ASST's prices (the same for both unless one hasn't traded pre-market yet)."""
    from report.current_prices import NEW_YORK, price_label
    labels = {ticker: price_label(quotes[ticker]) for ticker in ("MSTR", "ASST") if ticker in quotes}
    if not labels:
        return {}, ""
    if len(set(labels.values())) > 1:
        return labels, " · ".join(f"{ticker} {label.replace(' ET', '')}" for ticker, label in labels.items())
    label = next(iter(labels.values()))
    if label.startswith("close "):
        return labels, "Close · " + label.removeprefix("close ")
    day = datetime.fromisoformat(quotes["MSTR" if "MSTR" in labels else "ASST"]["as_of"]).astimezone(NEW_YORK)
    return labels, f"{label[0].upper()}{label[1:]} · {day:%a %b} {day.day}"


def _n(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _money(value, signed=True, digits=1):
    if value is None:
        return "—"
    sign = "−" if value < 0 else "+" if signed and value > 0 else ""
    amount = abs(value)
    if amount >= 1e9:
        return f"{sign}${amount / 1e9:,.2f}B"
    return f"{sign}${amount / 1e6:,.{digits}f}m"


def _pct(value, digits=1, signed=False, suffix="%"):
    if value is None:
        return "—"
    sign = "−" if round(value, digits) < 0 else "+" if signed and round(value, digits) > 0 else ""
    return f"{sign}{abs(value):,.{digits}f}{suffix}"


def _short(day):
    parsed = date.fromisoformat(day) if isinstance(day, str) else day
    return f"{parsed:%b} {parsed.day}"


def _clean(value: str) -> str:
    return value.replace("≈", "")


def _facts(rows, ticker, balance):
    matches = [row for row in rows if row["ticker"] == ticker and row["extracted"]["balanceDate"] == balance]
    return matches[-1]["extracted"]["facts"] if matches else {}


def _weekly_snapshots(rows, supplements, prices, ticker, through):
    """Complete dated balances at today's marks, newest last."""
    # A manually combined edition replaces its component for the weekly window;
    # the source filing remains available for earlier as-of views and baselines.
    combined_sources = {period["accession"] for row in rows
                        if row["ticker"] == ticker and row["extracted"]["balanceDate"] <= through
                        for period in row.get("manualReview", {}).get("combinedPeriods", [])
                        if period.get("accession") and period["accession"] != row["accession"]}
    out = {}
    for row in sorted(rows, key=lambda item: item.get("acceptedAt", "")):
        extraction = row["extracted"]
        if row["ticker"] != ticker or extraction["balanceDate"] > through or row["accession"] in combined_sources:
            continue
        snapshot = lr._snapshot(ticker, extraction["balanceDate"], extraction["facts"], supplements, prices)
        if lr._complete(snapshot):
            out[extraction["balanceDate"]] = snapshot
    return sorted(out.items())


def _windows(report, rows, supplements, prices):
    """Same number of weekly filings back for both companies (up to four)."""
    series = {c.ticker: _weekly_snapshots(rows, supplements, prices, c.ticker, c.balance_date) for c in report.companies}
    weeks = min(min(len(points) - 1 for points in series.values()), 4) if series else 0
    result = {}
    for company in report.companies:
        points = series[company.ticker]
        if weeks < 1 or len(points) <= weeks:
            result[company.ticker] = {}
            continue
        start_day, start = points[-1 - weeks]
        current = company.current
        shares_now, shares_then = comparable_share_counts(current, start)
        btc_now = current.btc_holdings / shares_now
        btc_then = start.btc_holdings / shares_then
        nav_now = net_treasury_nav(current, report.current_btc_price)
        # The start at its own edition's prices (owner's decision, Dec 21, 2026), so the window
        # includes BTC's move; without saved marks it stays at today's prices.
        facts = _facts(rows, company.ticker, start_day)
        dated = lr._dated_marks_snapshot(company.ticker, start_day, facts, supplements, prices, rows) if facts else None
        nav_then = net_treasury_nav(dated[1], dated[0]) if dated else net_treasury_nav(start, report.current_btc_price)
        result[company.ticker] = {
            "weeks": weeks, "start": start_day, "dated_prices": dated is not None,
            "btc": (btc_now / btc_then - 1) * 100,
            "nav": ((nav_now / shares_now) / (nav_then / shares_then) - 1) * 100
            if nav_now and nav_then and nav_now > 0 and nav_then > 0 else None,
        }
    return result


def _coverage(ticker, company, btc_price, extras, facts):
    bitcoin = btc_value(company.current, btc_price)
    liquid = liquid_assets(company.current)
    if ticker == "MSTR":
        kpis = (extras.get("strategy") or {}).get("btc") or {}
        annual = _n(kpis.get("totalAnnualDividends"))
        months = _n(kpis.get("usdMonthsOfDividends"))
        source = "strategy.com KPIs"
    else:
        strive = extras.get("strive") or {}
        rate = _n(strive.get("sata_rate_pct"))
        sata = _n(facts.get("sata_shares"))
        annual = _n(facts.get("annual_preferred_dividends_usd"))
        if annual is None:
            annual = sata * 100 * rate / 100 if sata and rate else None
        latest = (strive.get("cash") or [{}])[0]
        months = _n(latest.get("dividend_reserve_months"))
        source = ("SATA + SATS annual dividends from dated share counts and stated rates"
                  if facts.get("sats_shares") else
                  "strive.com dashboard, SATA stated rate " + (_pct(rate) if rate else "n/a"))
    years = (bitcoin + liquid) / annual if annual and bitcoin is not None and liquid is not None else None
    breakeven = annual / bitcoin * 100 if annual and bitcoin else None
    return months, years, breakeven, source


def _average_close(extras, start, end):
    """Mean BTC-USD daily close over (start, end], for an estimated purchase cost."""
    rows = ((extras.get("yahoo") or {}).get("BTC-USD") or {}).get("rows") or []
    closes = [row["close"] for row in rows if row.get("close") and start < row.get("date", "") <= end]
    return sum(closes) / len(closes) if closes else None


def _btc_cost(ticker, company, facts, extras, btc_price):
    """The week's bitcoin cost, with its source: filed figures first, an estimate last."""
    bought, sold = _n(facts.get("weekly_btc_purchases")), _n(facts.get("weekly_btc_sales"))
    start, end = company.prior_balance_date or "", company.balance_date or ""
    if ticker == "ASST" and _n(facts.get("weekly_btc_cost_usd")) is not None:
        return facts["weekly_btc_cost_usd"], "strive.com dashboard purchase cost"
    if ticker == "MSTR":
        cost = _n(facts.get("weekly_btc_cost_usd"))
        if cost is not None:
            return cost, "SEC 8-K aggregate purchase price"
        week = strategy_weeks().get(end) or {}
        if "btc_cost_usd" in week or "btc_sale_proceeds_usd" in week:
            return ((_n(week.get("btc_cost_usd")) or 0) - (_n(week.get("btc_sale_proceeds_usd")) or 0),
                    "SEC 8-K aggregate purchase price (data/strategy-weekly-8k.json)")
    else:
        trades = [row for row in (extras.get("strive") or {}).get("transactions") or []
                  if row.get("type") == "purchase" and start < (row.get("transaction_date") or "") <= end
                  and _n(row.get("cost")) and _n(row.get("btc_amount"))]
        if trades and bought:
            # Price the filed quantity at the dashboard's cost per BTC for the same dates.
            per_btc = sum(_n(row["cost"]) for row in trades) / sum(_n(row["btc_amount"]) for row in trades)
            return bought * per_btc, "strive.com dashboard purchase cost"
    if bought == 0 and not sold:
        return 0.0, "no purchases"
    if bought and not sold:
        price = _average_close(extras, start, end) or btc_price
        return bought * price, "estimate: BTC bought × average BTC close for the week"
    return None, ""


def _cost_basis(ticker, company, facts, extras, week_cost=(None, "")):
    """Aggregate and average BTC purchase cost at the balance date (test copy)."""
    if ticker == "MSTR":
        basis, average = _n(facts.get("btc_cost_basis_usd")), _n(facts.get("btc_average_cost_usd"))
        if basis and average:
            return basis, average, "SEC 8-K"
        week = strategy_weeks().get(company.balance_date) or {}
        if week.get("btc_cost_basis_usd") and week.get("btc_average_cost_usd"):
            return week["btc_cost_basis_usd"], week["btc_average_cost_usd"], "SEC 8-K (data/strategy-weekly-8k.json)"
        # Neither the feed nor the history has this week's totals: roll the prior filed basis
        # forward by this week's BTC cost (matches the filed totals to their $0.01B rounding).
        prior = strategy_weeks().get(company.prior_balance_date or "") or {}
        cost, source = week_cost
        held = company.current.btc_holdings
        sold = _n(facts.get("weekly_btc_sales"))  # a sale removes its cost, not its proceeds: no roll-forward
        if prior.get("btc_cost_basis_usd") and cost is not None and held and not sold:
            basis = prior["btc_cost_basis_usd"] + cost
            estimated = "estimated " if source.startswith("estimate") else ""
            return basis, basis / held, f"prior 8-K cost basis + this week's {estimated}BTC cost"
        return None, None, ""
    rows = sorted((row for row in (extras.get("strive") or {}).get("transactions") or []
                   if (row.get("transaction_date") or "") <= (company.balance_date or "")
                   and _n(row.get("total_cost_basis")) and _n(row.get("total_btc_holdings"))),
                  key=lambda row: row["transaction_date"])
    if not rows:
        return None, None, ""
    basis, held = _n(rows[-1]["total_cost_basis"]), _n(rows[-1]["total_btc_holdings"])
    return basis, basis / held, "strive.com dashboard cost basis"


def _warrants(ticker, company, facts, config, now):
    terms = (config or {}).get("asst_warrants")
    count = _n(facts.get("traditional_warrant_shares"))
    if ticker != "ASST" or not terms or not count:
        return None
    expires = datetime.fromisoformat(terms["expires_at"])
    if now >= expires:
        return None
    strike = terms["strike_usd"]
    price = company.stock_price
    return {"count": count, "strike": strike, "proceeds": count * strike, "expires": expires,
            "in_the_money": price - strike if price else None, "days": (expires.date() - now.astimezone(ET).date()).days}


def _split(net, gross=None) -> tuple[float | None, float | None]:
    """(money in, money out) behind a net capital figure: the reported gross pair when it adds up
    to the net, otherwise the net itself on its side."""
    if net is None:
        return None, None
    if gross and None not in gross and abs(gross[0] - gross[1] - net) < 1:
        return float(gross[0]), float(gross[1])
    return (float(net), 0.0) if net >= 0 else (0.0, float(-net))


def _preferred_split(activities, net) -> tuple[float | None, float | None, tuple]:
    """Preferred sold and bought back this week (series by series), and which series were bought back."""
    sold = bought = 0.0
    series = []
    for activity in activities or ():
        value = preferred_activity_capital(activity)
        if value is None:
            return (*_split(net), ())
        if activity.capital_method == "reported":
            add, remove = activity.reported_issuance_proceeds, activity.reported_repurchases_cash
        else:
            add, remove = _split(value)
        sold, bought = sold + add, bought + remove
        if remove > 0:
            series.append(activity.series)
    if net is None or abs(sold - bought - net) >= 1:
        return (*_split(net), ())
    return sold, bought, tuple(series)


# Two USD Reserve balances, each rounded to $0.01B in the 8-K: their difference is exact to ±$10m.
RESERVE_ROUNDING = 10_000_000


def funding_flows(e: CompanyExtras) -> tuple[list, list] | None:
    """The week's cash, each flow once with its direction: (money in, money out), each a list of
    (label, amount, kind). The two sides add up to the same total by construction. None when a
    piece is missing."""
    if None in (e.common_in, e.common_out, e.preferred_in, e.preferred_out, e.liquid_change):
        return None
    drawn = -e.liquid_change
    money_in, money_out = [], []
    if e.common_in > 0:
        money_in.append(("COMMON", e.common_in, "raise"))
    split_preferred = e.ticker == "ASST" and bool(e.preferred_by_series)
    if split_preferred:
        # Series rows replace the aggregate; never add both and double count.
        if (abs(sum(row[1] for row in e.preferred_by_series) - e.preferred_in) >= 1
                or abs(sum(row[2] for row in e.preferred_by_series) - e.preferred_out) >= 1):
            return None
        money_in.extend((series, amount, "raise") for series, amount, _ in e.preferred_by_series if amount > 0)
    elif e.preferred_in > 0:
        money_in.append(("PREF", e.preferred_in, "raise"))
    if drawn > 0:
        money_in.append(("FROM CASH", drawn, "cash"))
    if e.common_out > 0:
        money_out.append((f"{e.ticker} BUYBACK", e.common_out, "buyback"))  # "COMMON BUYBACK" is too wide in Broadsheet
    if split_preferred:
        money_out.extend((f"{series} BUYBACK", amount, "buyback")
                         for series, _, amount in e.preferred_by_series if amount > 0)
    elif e.preferred_out > 0:
        series = e.preferred_bought_back
        money_out.append((f"{series[0]} BUYBACK" if len(series) == 1 else "PREF BUYBACK", e.preferred_out, "buyback"))
    if e.btc_cost is None:
        funding = e.net_funding if e.net_funding is not None else 0.0
        if funding > 0:
            money_out.append(("BTC + Dividends", funding, "btc"))
    else:
        if e.btc_cost > 0:
            money_out.append(("BTC", e.btc_cost, "btc"))
        elif e.btc_cost < 0:
            money_in.append(("BTC SOLD", -e.btc_cost, "btc"))
        if (e.dividends or 0) > 0:
            money_out.append((e.residual_label, e.dividends, "divs"))
        elif (e.dividends or 0) < 0:  # rounding in the reported balances, when it outweighs the uses
            money_in.append(("OTHER", -e.dividends, "other"))
    if drawn < 0:
        money_out.append(("TO CASH", -drawn, "cash"))
    return money_in, money_out


def _flows_text(e: CompanyExtras) -> str:
    """The waterfall's rows in words, for audit.json: 'in COMMON +$246.2m, … · out STRC BUYBACK −$151.7m, …'."""
    flows = funding_flows(e)
    if flows is None:
        return "—"
    money_in, money_out = flows
    return (" · ".join(filter(None, (
        "in " + ", ".join(f"{label} {_money(amount)}" for label, amount, _ in money_in) if money_in else "",
        "out " + ", ".join(f"{label} {_money(-amount)}" for label, amount, _ in money_out) if money_out else ""))) or "none")


def _preferred_notional(ticker, company, facts, supplements, prices):
    """(notional preferred in USD, basis): $100 stated amount per share, the issuers' EV input.

    Strive's filing facts carry it; Strategy's comes from the dated series counts (STRE at €100
    × EUR/USD). Without a dated count, the liquidation claims stand in.
    """
    if ticker == "ASST":
        notional = _n(facts.get("preferred_notional_usd"))
        if notional is not None:
            return notional, "preferred notional"
    else:
        entry = ((supplements.get("balances") or {}).get(ticker) or {}).get(company.balance_date) or {}
        components = entry.get("components") or {}
        if not components:
            components = _reviewed_series(company.balance_date)
        eurusd = _n((((prices or {}).get("quotes") or {}).get("EURUSD=X") or {}).get("price"))
        shares = {series: _n((row or {}).get("shares")) for series, row in components.items()}
        if shares and None not in shares.values() and (eurusd or "STRE" not in shares):
            return (sum(count * 100 * (eurusd if series == "STRE" else 1) for series, count in shares.items()),
                    "preferred notional")
    claims = company.current.preferred_claims
    return claims, "preferred liquidation claims"


def _reviewed_series(balance_date: str) -> dict:
    """Strategy's per-series counts from a reviewed reconciliation for that balance date."""
    for path in sorted(lr.DATA.glob("reconciliation-*.json"), reverse=True):
        record = json.loads(path.read_text(encoding="utf-8"))
        if (record.get("strategy_shares") or {}).get("balance_date") == balance_date:
            return record.get("strategy_claims") or {}
    return {}


def build_preview(report: Report, prices: dict, feed: dict, extras: dict, *, now: datetime | None = None) -> MondayPreview:
    now = now or datetime.now(ET)
    view = build_report_view(report, prices=prices)
    rows = lr._merged_filings(feed, lr._load(lr.CHECKPOINT))
    supplements = lr.load_supplements(rows)
    config = json.loads(CONFIG.read_text(encoding="utf-8")) if CONFIG.exists() else {}
    windows = _windows(report, rows, supplements, prices)
    result = {}
    edition_notes = []
    for company in report.companies:
        ticker = company.ticker
        review = next((row.get("manualReview", {}) for row in rows if row["ticker"] == ticker
                       and row["extracted"]["balanceDate"] == company.balance_date), {})
        if review.get("panelNote"):
            edition_notes.append(review["panelNote"])
        facts = _facts(rows, ticker, company.balance_date)
        prior_facts = _facts(rows, ticker, company.prior_balance_date) if company.prior_balance_date else {}
        bitcoin = btc_value(company.current, report.current_btc_price)
        prior_bitcoin = btc_value(company.prior, report.prior_btc_price)
        current, prior = company.current, company.prior
        # Strive's amplification ratio: (notional preferred + debt) ÷ BTC value.
        notional = _n(facts.get("preferred_notional_usd"))
        prior_notional = _n(prior_facts.get("preferred_notional_usd"))
        notional = current.preferred_claims if notional is None else notional
        prior_notional = prior.preferred_claims if prior_notional is None else prior_notional
        amp = ((current.debt_principal + notional) / bitcoin * 100
               if bitcoin and current.debt_principal is not None and current.preferred_claims is not None else None)
        prior_amp = ((prior.debt_principal + prior_notional) / prior_bitcoin * 100
                     if prior_bitcoin and prior.debt_principal is not None and prior.preferred_claims is not None else None)
        liquid, prior_liquid = liquid_assets(current), liquid_assets(prior)
        liquid_change = liquid - prior_liquid if liquid is not None and prior_liquid is not None else None
        if (ticker == "ASST" and liquid_change is not None and prior.cash is not None
                and company.prior_securities_at_current_prices is not None):
            # Cash moved, not the STRC price: last week's STRC shares at this week's price, so only cash and
            # STRC shares bought or sold count (Dec 7, 2026: a $6.0m fall in STRC's value read as dividends).
            liquid_change = liquid - (prior.cash + company.prior_securities_at_current_prices)
        if ticker == "MSTR":
            reserve, cash = _n(facts.get("usd_reserve_usd")), _n(facts.get("usd_cash_usd"))
            detail = (f"{_money(reserve, False)} reserve + {_money(cash, False)} USD cash"
                      if None not in (reserve, cash) else "USD Reserve + USD Cash")
        else:
            # Strive's liquidity includes the STRC it holds; show that portion.
            detail = f"{_money(current.cash, False)} cash + {_money(current.marketable_securities, False)} STRC"
        metrics = calculate_company(company, report.current_btc_price, report.prior_btc_price)
        preferred_notional, notional_basis = _preferred_notional(ticker, company, facts, supplements, prices)
        ev_mnav, simple_mnav = mnavs(company.stock_price, per_share_count(current), current.debt_principal,
                                     preferred_notional, liquid, bitcoin)
        mnav_source = (f"market cap ({'basic' if ticker == 'MSTR' else 'fully diluted'} shares × price); "
                       f"EV = market cap + debt + {notional_basis} − cash and liquid assets; ÷ BTC holdings × BTC price")
        raised = (metrics.net_common_capital + metrics.net_preferred_capital
                  if None not in (metrics.net_common_capital, metrics.net_preferred_capital) else None)
        funding = raised - liquid_change if raised is not None and liquid_change is not None else None
        btc_cost, cost_source = _btc_cost(ticker, company, facts, extras, report.current_btc_price)
        stated = _n(facts.get("usd_reserve_dividends_interest_usd"))
        if stated is None and ticker == "MSTR":
            stated = _n((strategy_weeks().get(company.balance_date) or {}).get("reserve_dividends_interest_usd"))
        dividends = funding - btc_cost if funding is not None and btc_cost is not None else None
        dividends_stated = False
        if (ticker == "MSTR" and stated is not None and dividends is not None
                and abs(stated - dividends) <= RESERVE_ROUNDING):
            # The 8-K states the dividends paid from the USD Reserve but rounds the Reserve's balance to
            # $0.01B, so the balance change can be up to $10m off. Within that, the stated figure is the
            # exact one: Dividends shows it and the cash drawn follows (owner's decision, Dec 7, 2026).
            liquid_change -= stated - dividends
            funding = raised - liquid_change
            dividends, dividends_stated = stated, True
        if ticker == "MSTR":
            # Strategy's amplification (strategy.com KPI since Jul 23, 2026): BTC reserve ÷ net BTC reserve.
            kpi = _n(((extras.get("strategy") or {}).get("btc") or {}).get("amplification"))
            amp_x, amp_source = (kpi, "strategy.com KPI") if kpi else (metrics.net_btc_amplification, "derived")
            amp_change_x = metrics.amplification_change
        else:
            # Strive's own "Amplification Ratio" (its dashboard): (debt + preferred notional) ÷ BTC value.
            # Shown as exposure in ×: 1 + the ratio (a 50.5% ratio reads 1.51×).
            amp_x = 1 + amp / 100 if amp is not None else None
            amp_change_x = (amp - prior_amp) / 100 if amp is not None and prior_amp is not None else None
            amp_source = "Strive's Amplification Ratio: (debt + preferred notional) ÷ BTC value"
        months, years, breakeven, source = _coverage(ticker, company, report.current_btc_price, extras, facts)
        key = "strategy_reserve_floor_months" if ticker == "MSTR" else "strive_reserve_goal_months"
        target = _n((config.get(key) or {}).get("value"))
        if ticker == "MSTR":
            strc = ((next((row for row in rows if row["ticker"] == ticker and row["extracted"]["balanceDate"] == company.balance_date), {})
                     .get("extracted") or {}).get("securities") or {}).get("STRC") or {}
            bought_back = _n(strc.get("repurchasedShares"))
            note = "STRC buyback" if bought_back else "STRC · STRF · STRK · STRD"
        else:
            change = _n(facts.get("net_sata_shares_change"))
            note = f"SATA {change / 1e3:+,.0f}k sh" if change is not None else "SATA"
            if facts.get("sats_shares"):
                note += f" · SATS {facts['sats_shares'] / 1e6:g}m sh"
        cost_basis, average_cost, basis_source = _cost_basis(ticker, company, facts, extras, (btc_cost, cost_source))
        common_in, common_out = _split(metrics.net_common_capital, None if metrics.common_capital_estimated
                                       else (metrics.common_issuance_cash, metrics.common_buybacks_cash))
        preferred_in, preferred_out, bought_back = _preferred_split(company.preferred_activity, metrics.net_preferred_capital)
        by_series = []
        if ticker == "ASST":
            for activity in company.preferred_activity:
                amount = preferred_activity_capital(activity)
                if amount is None:
                    by_series = []
                    break
                add, remove = ((activity.reported_issuance_proceeds, activity.reported_repurchases_cash)
                               if activity.capital_method == "reported" else _split(amount))
                by_series.append((activity.series, add, remove))
        result[ticker] = CompanyExtras(
            ticker=ticker, amplification_pct=amp,
            amplification_x=amp_x, amplification_change_x=amp_change_x, amplification_source=amp_source,
            common_capital=metrics.net_common_capital, preferred_capital=metrics.net_preferred_capital,
            preferred_note=note, btc_bought=_n(facts.get("weekly_btc_purchases")), btc_held=current.btc_holdings,
            common_in=common_in, common_out=common_out, preferred_in=preferred_in, preferred_out=preferred_out,
            preferred_by_series=tuple(by_series),
            preferred_bought_back=bought_back,
            amplification_change_pp=amp - prior_amp if amp is not None and prior_amp is not None else None,
            btc_cost=btc_cost, btc_cost_source=cost_source, stated_dividends=stated,
            reported_btc_purchase_price=_n(review.get("reported_weekly_average_btc_price_usd")),
            dividends=dividends, dividends_stated=dividends_stated,
            residual_label="Dividends",
            balance_source=review.get("balanceSource", "SEC 8-K"),
            preferred_pct=current.preferred_claims / bitcoin * 100 if bitcoin and current.preferred_claims is not None else None,
            debt_pct=current.debt_principal / bitcoin * 100 if bitcoin and current.debt_principal is not None else None,
            net_leverage_pct=(current.debt_principal - liquid) / bitcoin * 100 if bitcoin and liquid is not None and current.debt_principal is not None else None,
            raised=raised, liquid_balance=liquid, liquid_change=liquid_change, liquid_detail=detail, net_funding=funding,
            reserve_months=months, target_months=target, target_kind="floor" if ticker == "MSTR" else "goal",
            coverage_years=years, breakeven_pct=breakeven, coverage_source=source,
            window=windows.get(ticker, {}), warrants=_warrants(ticker, company, facts, config, now),
            cost_basis=cost_basis, average_cost=average_cost, cost_source=basis_source,
            ev_mnav=ev_mnav, simple_mnav=simple_mnav, mnav_source=mnav_source,
            filing_url=next((row.get("primaryDocumentUrl") for row in reversed(rows) if row["ticker"] == ticker
                             and row["extracted"]["balanceDate"] == company.balance_date), None))
    period = report.capital_period_label.split("·")[-1].strip()
    kicker = f"THE DIGITAL CREDIT REPORT  ·  MONDAY  ·  8-K WEEK {period.upper()}"
    dates = " · ".join(f"{c.name} {_short(c.balance_date)}" for c in report.companies if c.balance_date)
    subtitle = f"What the period's filings did to each common share  ·  Balances: {dates}"
    notes = tuple(edition_notes) + tuple(f"{t} data stale" for t in extras.get("stale", []) if t != "markets")  # markets: Friday test copy only
    labels, stamp = _price_stamp((prices or {}).get("quotes") or {})
    return MondayPreview(report, view, result, kicker, subtitle, notes, f"8-K week {period}", labels, stamp)


# ── rendering ───────────────────────────────────────────────────────────────
# Portrait, phone-first: 1440 px wide so a phone shows it ~0.27× (see draw.T_*).
# Both company cards share one row grid so every figure lines up across.
VARIANTS = {"headline": "A · Headline", "ledger": "B · Ledger", "waterfall": "C · Waterfall"}
DEFAULT_VARIANT = "waterfall"
TOP_H = 372        # the variant-specific funding block
ROW_H = 76         # per-share rows


def _tone_text(text, p):
    stripped = text.replace("≈", "").strip()
    return p.positive if stripped.startswith("+") else p.negative if stripped.startswith("−") else p.ink


def _cover_note(e: CompanyExtras):
    if not e.reserve_months or not e.target_months:
        return ""
    if e.target_kind == "goal":
        gap = e.reserve_months - e.target_months
        return f"at {e.target_months:.0f}-mo goal" if abs(gap) < .5 else f"{gap:+.0f} vs {e.target_months:.0f}-mo goal"
    return f"{e.reserve_months / e.target_months:.1f}× floor"


def _btc(value, signed=False):
    if value is None:
        return "—"
    sign = "+" if signed and value > 0 else "−" if value < 0 else ""
    digits = 0 if abs(value) >= 100 or float(value).is_integer() else 2
    return f"{sign}{abs(value):,.{digits}f} BTC"


def _one_decimal(text: str) -> str:
    """"+12.08%" → "+12.1%" for the growth grid."""
    raw = _clean(text).strip()
    try:
        value = float(raw.replace("−", "-").replace("+", "").replace("%", "").replace(",", ""))
    except ValueError:
        return raw
    return _pct(value, 1, True)


def _cash_line(e: CompanyExtras):
    change = e.liquid_change
    if change is None:
        return f"Cash on hand {_money(e.liquid_balance, False)}"
    verb = "drew" if change < 0 else "added" if change > 0 else "unchanged"
    amount = f" {_money(abs(change), False)}" if change else ""
    return f"Cash {verb}{amount} · {_money(e.liquid_balance, False)} on hand"


CASH_BOX_H = 96
COST_BOX_H = 104   # test copy: the bitcoin cost box


def _cash_box(canvas, e, L, R, y, p, headline=None):
    """The cash balance and what it is made of (Strive: cash + STRC held)."""
    box = (L, y, R, y + CASH_BOX_H)
    themes.inset(canvas, box, p.cash, min(10, p.radius + 4), p)
    canvas.cells(box, [[(headline or _cash_line(e), T_LABEL, p.ink, False), (e.liquid_detail, T_MIN, p.muted, False)]],
                 inset=36)


def _common_note(e: CompanyExtras):
    if e.ticker == "ASST":
        return "estimate"
    return "no shares sold" if not e.common_capital else "MSTR"


def _top_headline(canvas, e, L, R, y, p, stripe):
    """A · Headline: the two ATMs as big tiles, then one cash line."""
    half = (R - L - 20) / 2
    for n, (label, value, note) in enumerate((("COMMON ATM", e.common_capital, _common_note(e)),
                                             ("PREFERRED ATM", e.preferred_capital, e.preferred_note))):
        x = L + n * (half + 20)
        themes.inset(canvas, (x, y, x + half, y + 210), p.tint, min(10, p.radius + 4), p)
        canvas.text(x + 18, y + 18, label, T_MIN, stripe, True, max_width=half - 36)
        text = _money(value)
        canvas.text(x + 18, y + 62, text, T_BIG - 4, _tone_text(text, p), True, max_width=half - 36)
        canvas.text(x + 18, y + 150, note, T_MIN, p.muted, max_width=half - 36)
    _cash_box(canvas, e, L, R, y + 236, p)


def _top_ledger(canvas, e, L, R, y, p, stripe):
    """B · Ledger: common + preferred = raised, with cash kept apart below."""
    rows = (("Common ATM", e.common_capital, _common_note(e) if e.ticker == "ASST" else ""),
            ("Preferred ATM", e.preferred_capital, e.preferred_note))
    for label, value, note in rows:
        text = _money(value)
        canvas.text(L, y, label, T_BODY, p.muted)
        if note:
            canvas.text(L, y + 42, note, T_MIN, p.soft, max_width=(R - L) * .55)
        canvas.text(R, y + 8, text, T_VALUE, _tone_text(text, p), True, align="right")
        y += 92
    canvas.draw.line((L, y - 4, R, y - 4), fill=p.line, width=2)
    text = _money(e.raised)
    canvas.text(L, y + 12, "Raised", T_BODY, p.ink, True)
    canvas.text(R, y + 6, text, T_VALUE, p.ink, True, align="right")
    _cash_box(canvas, e, L, R, y + 86, p)


def cash_step_label(e: CompanyExtras) -> str:
    """FROM CASH when the balance fell (it funded buying), TO CASH when it rose."""
    return "TO CASH" if (e.liquid_change or 0) > 0 else "FROM CASH"


def _top_waterfall(canvas, e, L, R, y, p, stripe):
    """C · Waterfall: the week's cash, money in then money out.

    One row per flow, so every label and amount stays at phone size. The bars climb
    from $0 with money in (common and preferred sold, cash drawn) and step back to $0
    with money out (buybacks, BTC, Dividends, cash kept): the last bar ends on zero, which
    is the check that the two sides match. Money in is green with its +; money out
    keeps its − in the normal ink, since buying bitcoin is not a loss. BTC is the
    week's bitcoin cost; Dividends is the rest (dividends, interest and fees).
    """
    flows = funding_flows(e)
    if flows is None:
        canvas.text(L, y + 60, "Funding detail unavailable", T_BODY, p.muted)
        return
    money_in, money_out = flows
    fills = {"raise": p.positive, "cash": p.soft, "buyback": p.negative, "btc": stripe,
             "divs": mix(stripe, p.card, .45), "other": p.soft}
    rows, level = [], 0.0
    for label, amount, kind in money_in:
        rows.append((label, _money(amount), level, level + amount, fills[kind], p.positive))
        level += amount
    total = level
    for label, amount, kind in money_out:
        rows.append((label, _money(-amount), level - amount, level, fills[kind], p.ink))
        level -= amount
    if not rows or total <= 0:
        canvas.text(L, y + 60, "No funding activity this week", T_BODY, p.muted)
    else:
        # Five rows keep the full 50 px rhythm; a busier week (up to seven) tightens rows and bars.
        room, gap = TOP_H - CASH_BOX_H - 20, 12
        row_h = min(50, (room - 6) / len(rows))
        bar = min(34, row_h - 16)
        split = len(money_in)
        middles = [y + 10 + bar / 2 + n * row_h + (gap if n >= split else 0) for n in range(len(rows))]
        label_w = min(230, max(180, max(width(row[0], T_MIN, True) for row in rows) + 14))
        value_w = 150
        bx0, bx1 = L + label_w, R - value_w - 10
        px = lambda v: bx0 + v / total * (bx1 - bx0)
        # Zero on the left; the bars climb with money in and come back to zero with money out.
        canvas.line([(px(0), middles[0] - bar / 2 - 6), (px(0), middles[-1] + bar / 2 + 6)], p.soft, 2, dashed=True, dash=(4, 4))
        if 0 < split < len(rows):  # the rule between money in and money out: dashed grey on Bloomberg, a hairline elsewhere
            rule = (middles[split - 1] + middles[split]) / 2
            if p.dotted_axis:
                canvas.line([(L, rule), (R, rule)], p.soft, 2, dashed=True, dash=(4, 4))
            else:
                canvas.draw.line((L, rule, R, rule), fill=p.line, width=2)
        for n, (label, text, a, b, color, tone) in enumerate(rows):
            middle = middles[n]
            fill = color if isinstance(color, tuple) else mix(color, p.card, .85)  # Dividends arrives pre-tinted
            canvas.draw.rounded_rectangle((px(a), middle - bar / 2, max(px(b), px(a) + 4), middle + bar / 2),
                                          radius=min(4, p.radius), fill=fill)
            # Both texts are centered on the bar by their capitals.
            canvas.text(L, middle - cap_middle(T_MIN), label, T_MIN, p.muted, True, max_width=label_w - 10)
            canvas.text(R, middle - cap_middle(T_LABEL), text, T_LABEL, tone, True, align="right", max_width=value_w)
            if n + 1 < len(rows):  # each bar starts where the last one ended
                edge = b if n < split else a
                canvas.line([(px(edge), middle + bar / 2), (px(edge), middles[n + 1] - bar / 2)], p.soft, 2,
                            dashed=True, dash=(4, 4))
    _cash_box(canvas, e, L, R, y + TOP_H - CASH_BOX_H, p, f"Cash on hand {_money(e.liquid_balance, False)}")


TOPS = {"headline": _top_headline, "ledger": _top_ledger, "waterfall": _top_waterfall}


# The official wordmarks (assets/<name>.png): where their capitals start and sit (Strategy's "S",
# Strive's letters), in source pixels. They are drawn so Strategy's lowercase matches Strive's capitals.
LOGO_CAPS = {"strategy": (17, 207), "strive": (19, 149)}
LOGO_CAP_HEIGHT = {"strategy": 40, "strive": 32}


def _dark(color) -> bool:
    r, g, b = ImageColor.getrgb(color) if isinstance(color, str) else tuple(color)[:3]
    return .2126 * r + .7152 * g + .0722 * b < 128


@lru_cache(maxsize=16)
def logo_art(name: str, ink: str, cap: int) -> tuple[Image.Image, float]:
    """The wordmark with its black recolored to ``ink`` (Strive's orange bar kept), scaled so its
    capitals are ``cap`` px tall. Returns the image and its capitals' middle, from the image top."""
    with Image.open(ASSETS / f"{name}.png") as asset:
        art = asset.convert("RGBA")
    box = art.getchannel("A").getbbox()
    art = art.crop(box)
    pixels = np.asarray(art).copy()
    pixels[pixels[..., :3].max(axis=2) < 90, :3] = ImageColor.getrgb(ink)
    top, base = LOGO_CAPS[name]
    scale = cap / (base - top)
    size = (round(art.width * scale), round(art.height * scale))
    art = Image.fromarray(pixels, "RGBA").convert("RGBa").resize(size, Image.Resampling.LANCZOS).convert("RGBA")
    return art, ((top + base) / 2 - box[1]) * scale


def _logo(canvas, c, theme, p, x, middle):
    """The company's wordmark as its name, its capitals centered on ``middle``: white on dark cards."""
    if theme.key == "classic" or theme.decor == "orbit" and p.card.startswith("#F"):
        from report.png_export import _Canvas  # approved logo artwork
        host = _Canvas.__new__(_Canvas)
        host.image, host.draw = canvas.image, canvas.draw
        host.logo(c, x, round(middle - 36))
        return
    if c.logo not in LOGO_CAPS:
        canvas.text(x, middle - cap_middle(T_VALUE), c.name.upper(), T_VALUE, p.ink, True)
        return
    art, art_middle = logo_art(c.logo, "#FFFFFF" if _dark(p.card) else p.ink, LOGO_CAP_HEIGHT[c.logo])
    canvas.image.paste(art, (round(x), round(middle - art_middle)), art)


def _amplification(e: CompanyExtras) -> tuple[str, str]:
    """Each issuer's own figure, as that issuer states it (owner's decision, Dec 7, 2026). Strategy: a
    multiple (1.53×), its weekly change in ×. Strive: its Amplification Ratio in % (102%), its weekly
    change in percentage points."""
    if e.ticker == "MSTR" and e.amplification_x is not None:
        return _multiple(e.amplification_x), _pct(e.amplification_change_x, 2, True, "×")
    return _pct(e.amplification_pct, 0), _pct(e.amplification_change_pp, 1, True, " pp")


def _multiple(value) -> str:
    return f"{value:.2f}×" if value is not None else "—"


def _share_change(c: CompanyView):
    text = _clean(c.shares.change)
    # "+2.03m (+2.14%) WoW" → "+2.14%"
    if "(" in text and ")" in text:
        return text[text.index("(") + 1:text.index(")")]
    return text.replace(" WoW", "")


def _company(canvas: Canvas, c: CompanyView, e: CompanyExtras, report_company, index: int, theme, p, variant,
             btc_price=None):
    x0 = MARGIN + index * (PANEL + GAP)
    x1 = x0 + PANEL
    L, R = x0 + INSET, x1 - INSET
    top, bottom = CARD_TOP, HEIGHT - MARGIN
    stripe = p.company(c.ticker)
    themes.card(canvas, (x0, top, x1, bottom), p, stripe, theme, 6)
    # The name row (wordmark and share price) is centered between the stripe and the ticker line.
    name_middle = (top + 6 + top + 96) / 2
    _logo(canvas, c, theme, p, L, name_middle)
    canvas.text(R, name_middle - cap_middle(T_VALUE), c.stock_price, T_VALUE, p.ink, True, align="right")
    canvas.text(L, top + 102, f"{c.ticker} · balance {_short(report_company.balance_date)}", T_MIN, p.muted)
    # Two mNAVs stacked at the right, beside the ticker line: EV ÷ BTC NAV, then market cap ÷ BTC NAV.
    for line_y, label, value in ((top + 84, "EV mNAV", e.ev_mnav), (top + 116, "BTC mNAV", e.simple_mnav)):
        shown = _multiple(value)
        canvas.text(R, line_y, shown, T_MIN, stripe, True, align="right")
        canvas.text(R - width(shown, T_MIN, True) - 12, line_y, label, T_MIN, p.muted, align="right")
    canvas.draw.line((L, top + 146, R, top + 146), fill=p.rule or p.line, width=2)

    # Bitcoin bought — the point of the week — then how it was funded.
    y = top + 168
    canvas.text(L, y, "BITCOIN BOUGHT", T_MIN, p.muted, True)
    canvas.text(R, y, "HELD", T_MIN, p.muted, True, align="right")
    # Both figures sit midway between their labels and the funding block's first row (top + 308).
    middle = (y + cap_height(T_MIN) + top + 308) / 2
    canvas.text(L, middle - cap_middle(T_BIG + 8), _btc(e.btc_bought, True), T_BIG + 8, p.ink, True, max_width=(R - L) * .6)
    canvas.text(R, middle - cap_middle(T_VALUE - 4), _btc(e.btc_held), T_VALUE - 4, p.ink, True, align="right",
                max_width=(R - L) * .4)
    y = top + 300
    TOPS.get(variant, _top_waterfall)(canvas, e, L, R, y, p, stripe)

    # Per share: value and weekly change.
    y += TOP_H + 36
    value_x = L + (R - L) * .74
    canvas.text(L, y, "PER SHARE", T_MIN, p.muted, True)
    canvas.text(R, y, "WEEK", T_MIN, p.muted, True, align="right")
    y += 44
    rows = (("BTC / share", _clean(c.bitcoin.value).replace(" sats", ""), c.bitcoin.short_change, True),
            ("NAV / share", _clean(c.nav_per_share), _clean(c.nav_change.value), True),
            ("Amplification", *_amplification(e), False),
            ("Shares", c.shares.value, _share_change(c), False))
    for label, value, delta, toned in rows:
        canvas.text(L, y + 6, label, T_BODY, p.ink, True, max_width=(R - L) * .36)
        canvas.text(value_x, y, value, T_VALUE - 2, p.ink, True, align="right", max_width=(R - L) * .38)
        canvas.text(R, y + 6, delta, T_BODY, _tone_text(delta, p) if toned else p.muted, True, align="right",
                    max_width=(R - L) * .25)
        y += ROW_H
    if e.warrants:
        w = e.warrants
        canvas.pill(L, y - 6, f"{w['count'] / 1e6:.1f}M WARRANTS @ ${w['strike']:.0f} · DUE {w['expires']:%b} {w['expires'].day}".upper(),
                    T_MIN, p.card, stripe, pad=(14, 6))
    y += 58

    # Coverage against each issuer's own target.
    box_h = 132
    radius = min(12, p.radius)
    themes.inset(canvas, (L - 12, y, R + 12, y + box_h), p.tint, radius, p)
    on_target = e.reserve_months and e.target_months and e.reserve_months >= e.target_months - .5
    # Every cell carries a short note so the three stacks share one centered grid.
    cells = (("USD COVER", f"{e.reserve_months:.0f} mo" if e.reserve_months else "—", _cover_note(e),
              p.positive if on_target else p.soft, bool(on_target)),
             ("COVERAGE", f"{e.coverage_years:.0f} yrs" if e.coverage_years else "—", "of dividends", p.soft, False),
             ("BREAK-EVEN", f"{_pct(e.breakeven_pct, 2)}" if e.breakeven_pct else "—", "BTC gain / yr", p.soft, False))
    canvas.cells((L - 12, y, R + 12, y + box_h),
                 [[(label, T_MIN, p.muted, True), (value, T_VALUE - 4, p.ink, True), (note, T_MIN, color, bold)]
                  for label, value, note, color, bold in cells], gap=16)
    y += box_h + 20

    # What the bitcoin cost, and where the price sits against it.
    gain = btc_price / e.average_cost * 100 - 100 if btc_price and e.average_cost else None
    themes.inset(canvas, (L - 12, y, R + 12, y + COST_BOX_H), p.tint, radius, p)
    cells = (("AVG COST", f"${e.average_cost:,.0f}" if e.average_cost else "—", p.ink),
             ("VS COST", _pct(gain, 1, True), _tone_text(_pct(gain, 1, True), p)),
             ("COST BASIS", _money(e.cost_basis, False), p.ink))
    canvas.cells((L - 12, y, R + 12, y + COST_BOX_H),
                 [[(label, T_MIN, p.muted, True), (value, T_VALUE - 4, color, True)] for label, value, color in cells])
    y += COST_BOX_H + 20

    # Growth: the same multi-week window for both companies, then QTD and YTD.
    weeks = e.window.get("weeks")
    columns = [(f"{weeks} WK" if weeks else "WK", _pct(e.window.get("btc"), 1, True) if weeks else "—",
                _pct(e.window.get("nav"), 1, True) if weeks else "—")]
    columns += [(period.period, _one_decimal(period.btc_growth), _one_decimal(period.nav_growth)) for period in c.periods[:2]]
    box_h = min(186, bottom - 28 - y)
    box = (L - 12, y, R + 12, y + box_h)
    themes.inset(canvas, box, p.tint, radius, p)
    table = [[("GROWTH", T_MIN, p.muted, True), ("BTC / share", T_BODY - 2, p.ink, True), ("NAV / share", T_BODY - 2, p.ink, True)]]
    table += [[(label, T_MIN, p.muted, True), (btc, T_BODY + 2, _tone_text(btc, p), True), (nav, T_BODY + 2, _tone_text(nav, p), True)]
              for label, btc, nav in columns]
    label_share = .36
    canvas.cells(box, table, gap=34, inset=8,
                 widths=[label_share] + [(1 - label_share) / len(columns)] * len(columns))


def _header(canvas, preview, theme, p):
    view = preview.view
    on_space = theme.decor == "orbit"
    light = "#F3F1EC" if on_space else p.ink
    muted = "#AEB6D6" if on_space else p.muted
    themes.kicker(canvas, MARGIN, WIDTH - MARGIN, "DIGITAL CREDIT REPORT · MONDAY", preview.period.upper(), p, theme)
    themes.title(canvas, MARGIN, 146, TITLE, 76, p, theme, on_space=on_space)
    canvas.text(MARGIN, SUBTITLE_MIDDLE - cap_middle(T_VALUE - 6), f"BTC {view.btc_price}", T_VALUE - 6, light, True)
    # When the stock prices were taken (pre-market, live or the close), not when the image was drawn.
    stamp = preview.price_stamp or view.report_time.replace("Updated ", "", 1)
    canvas.text(WIDTH - MARGIN, SUBTITLE_MIDDLE - cap_middle(T_MIN, False), stamp, T_MIN, muted, align="right", max_width=760)


def render_png(preview: MondayPreview, theme: themes.Theme = themes.DEFAULT, variant: str = DEFAULT_VARIANT) -> tuple[bytes, list[str]]:
    p = theme.monday
    with fontset(theme.fontset):
        canvas = Canvas((WIDTH, HEIGHT), p.bg, floor=T_MIN)
        canvas.theme = theme
        themes.background(canvas, p, theme, header_height=226, orbit_at=(1060, 92, .6))
        if theme.decor == "none":
            canvas.draw.rectangle((0, 0, WIDTH, 8), fill=p.accent)
        _header(canvas, preview, theme, p)
        for index, company in enumerate(preview.view.companies):
            source = next(item for item in preview.report.companies if item.ticker == company.ticker)
            _company(canvas, company, preview.extras[company.ticker], source, index, theme, p, variant,
                     preview.report.current_btc_price)
        png = canvas.save(metadata={"Title": "The Accretion Ledger", "Theme": theme.key, "Variant": variant})
    return png, canvas.overflows


def _stated_dividends_note(e) -> str:
    """Strategy's 8-K dividends and interest beside Dividends. Dividends is what the cash change leaves, so it is net of
    interest earned on cash as well as the 8-K's rounding (Oct 5, 2026: $142.5m stated, $117.3m Dividends, after
    $22.2m of STRC buybacks were funded with interest earned)."""
    if e.dividends_stated:
        return (f"Strategy's Dividends is the 8-K's figure for dividends and interest paid from the USD Reserve, "
                f"{_money(e.stated_dividends, False)}. The 8-K rounds the Reserve's balance to $0.01B, so the cash "
                "drawn is what that figure, the buybacks and the bitcoin leave after the week's raise.")
    text = f"Strategy's 8-K put the week's dividends and interest at {_money(e.stated_dividends, False)}"
    gap = None if e.dividends is None else e.stated_dividends - e.dividends
    if gap is not None and abs(gap) >= 50_000:
        text += f", {_money(abs(gap), False)} {'more' if gap > 0 else 'less'} than Dividends"
    return (text + ". Dividends is what the week's cash change leaves after buybacks and bitcoin, so it is net of other "
            "income, such as interest earned on cash, and of the 8-K's rounding of balances to $0.01B.")


def notes(preview: MondayPreview) -> list[str]:
    """Footnotes for the web page; the X image carries none."""
    sources = " · ".join(f"{e.ticker}: {e.coverage_source}" for e in preview.extras.values())
    windows = " · ".join(f"{e.ticker} since {_short(e.window['start'])}" for e in preview.extras.values() if e.window.get("start"))
    costs = " · ".join(f"{e.ticker}: {e.btc_cost_source}" for e in preview.extras.values() if e.btc_cost_source)
    stated = " ".join(_stated_dividends_note(e) for e in preview.extras.values()
                      if e.ticker == "MSTR" and e.stated_dividends is not None)
    return [line for line in (
        "Capital raised = ATM and other disclosed issuance − repurchases, common and preferred. Cash is an existing balance, never counted as a raise. "
        "The waterfall is the week's cash, each flow once: money in (common and preferred sold, cash drawn) climbs from $0, "
        "money out (buybacks, BTC, Dividends, cash kept) steps back to $0, so the two sides match. "
        "Strive's common figure is an estimate: net share change × activity-period VWAP.",
        f"BTC = the week's bitcoin purchase cost, fees included ({costs}). Dividends = the rest of the week's funding: preferred "
        f"dividends and interest, plus fees and other uses. {stated}".strip(),
        "Amplification uses each issuer's own formula, as that issuer states it. Strategy: BTC reserve ÷ net BTC reserve "
        "(BTC + USD − debt − preferred), a multiple, its strategy.com KPI since July 23, 2026; weekly change in ×. Strive: "
        "(debt + preferred notional) ÷ BTC value, a percent, the \"Amplification Ratio\" on its treasury dashboard; weekly "
        "change in percentage points; Strive has no debt. The two measure different things and are not comparable. Weekly "
        "changes come from the filed balances.",
        "NAV, price/NAV, coverage and growth are estimates from dated balances and reconstructed preferred "
        "claims at the displayed prices. NAV/share changes, weekly, multi-week, QTD and YTD, value each starting balance at "
        "its own date's BTC price (and EUR/USD or STRC price), so they include BTC's move. Per-share figures divide by Strategy's basic "
        "Class A + B shares and by Strive's fully diluted shares (Class A + B + options + RSUs/RSAs, warrants excluded: "
        "the 8-K's \"Assumed Fully Diluted Shares\", Strive's dashboard default). ASST's NAV/share and price/NAV use "
        "that dashboard basis, with differences from unpaid preferred accruals and market-price timing.",
        "USD cover = months of dividend (and, for Strategy, interest) obligations held in USD, read against Strategy's 12-month "
        "floor and Strive's 18-month goal. Coverage = (BTC + cash) ÷ annual obligations; break-even = obligations ÷ BTC value. "
        f"{sources}.",
        f"Multi-week growth window: {windows}." if windows else "",
        ("Avg cost = aggregate bitcoin purchase price ÷ BTC held, fees included; vs cost = BTC price ÷ avg cost − 1; "
         "cost basis = the aggregate purchase price. "
         + " · ".join(f"{e.ticker}: {e.cost_source}" for e in preview.extras.values() if e.cost_source) + "."),
        *preview.notes,
    ) if line]


def audit_rows(preview: MondayPreview) -> list[dict]:
    """Plain-text values an auditor can check against primary sources."""
    rows = [{"metric": "BTC price", "value": preview.view.btc_price, "source": "api.strategy.com bitcoinKpis"}]
    for company in preview.view.companies:
        extra = preview.extras[company.ticker]
        report = next(c for c in preview.report.companies if c.ticker == company.ticker)
        rows += [
            {"metric": f"{company.ticker} price", "value": f"{company.stock_price} ({preview.price_labels.get(company.ticker, '—')})",
             "source": "Yahoo Finance, else CNBC (pre-market before the open, live in session, else the close)"},
            {"metric": f"{company.ticker} balance date", "value": report.balance_date, "source": "SEC 8-K"},
            {"metric": f"{company.ticker} bitcoin bought", "value": company.btc_activity[0].value if company.btc_activity else "—", "source": "SEC 8-K"},
            {"metric": f"{company.ticker} total BTC held", "value": company.total_bitcoin.value if company.total_bitcoin else "—", "source": "SEC 8-K"},
            {"metric": f"{company.ticker} net common capital", "value": company.common.value, "source": "SEC 8-K ATM table" if company.ticker == "MSTR" else "share change × VWAP (est.)"},
            {"metric": f"{company.ticker} preferred capital", "value": company.preferred.value, "source": "SEC 8-K"},
            {"metric": f"{company.ticker} cash balance / change", "value": f"{_money(extra.liquid_balance, False)} / {_money(extra.liquid_change)} ({extra.liquid_detail})", "source": extra.balance_source},
            {"metric": f"{company.ticker} funding (raised + cash drawn)", "value": _money(extra.net_funding, False), "source": "derived"},
            {"metric": f"{company.ticker} BTC (bitcoin cost)", "value": _money(extra.btc_cost, False), "source": extra.btc_cost_source or "—"},
            {"metric": f"{company.ticker} {extra.residual_label} (funding − BTC)", "value": _money(extra.dividends, False),
             "source": "derived" + (f"; 8-K dividends + interest {_money(extra.stated_dividends, False)}" if extra.stated_dividends is not None else "")},
            {"metric": f"{company.ticker} money in / money out", "value": _flows_text(extra),
             "source": "8-K gross issuance and repurchases, cash change, BTC cost, Dividends"},
            {"metric": f"{company.ticker} NAV / share (est.)", "value": _clean(company.nav_per_share), "source": "derived"},
            {"metric": f"{company.ticker} BTC cost basis / average", "value":
             f"{_money(extra.cost_basis, False)} / ${extra.average_cost:,.0f}" if extra.average_cost else "—",
             "source": extra.cost_source or "—"},
            {"metric": f"{company.ticker} price / NAV ({'basic' if company.ticker == 'MSTR' else 'fully diluted'} shares)",
             "value": _clean(company.price_to_nav), "source": "derived"},
            {"metric": f"{company.ticker} EV mNAV", "value": _multiple(extra.ev_mnav), "source": extra.mnav_source},
            {"metric": f"{company.ticker} BTC mNAV (market cap ÷ BTC NAV)", "value": _multiple(extra.simple_mnav),
             "source": extra.mnav_source.split(";")[0] + "; ÷ BTC holdings × BTC price"},
            {"metric": f"{company.ticker} sats per share", "value": company.bitcoin.value, "source": "derived"},
            {"metric": f"{company.ticker} amplification ({'BTC reserve ÷ net BTC reserve' if company.ticker == 'MSTR' else '(debt + preferred notional) ÷ BTC value'})",
             "value": " / ".join(_amplification(extra)), "source": extra.amplification_source},
            {"metric": f"{company.ticker} USD cover (months)", "value": f"{extra.reserve_months:.1f} ({_cover_note(extra)})" if extra.reserve_months else "—", "source": extra.coverage_source},
            {"metric": f"{company.ticker} {extra.window.get('weeks', '?')}-week BTC/share", "value": _pct(extra.window.get("btc"), 2, True), "source": f"since {extra.window.get('start', '—')}"},
            {"metric": f"{company.ticker} QTD BTC/share", "value": next((_clean(p.btc_growth) for p in company.periods if p.period == "QTD"), "—"), "source": "derived"},
        ]
    return rows

