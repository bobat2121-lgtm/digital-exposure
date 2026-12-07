"""Independent audit of the Monday, Wednesday and Friday panels.

Recomputes each headline figure from raw inputs, cross-checks it against the
issuers' own published KPIs (strategy.com, Strive's dashboard), and checks
every source's freshness. Writes checks.json and prints a table.

  python scripts/audit_panels.py --out previews          # live data
  python scripts/audit_panels.py --out previews --strict  # exit 1 on any FAIL

Status: PASS (within tolerance), WARN (explainable difference or aging data),
FAIL (wrong, missing or stale beyond its schedule).
"""
from __future__ import annotations

from argparse import ArgumentParser
from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import panels  # noqa: E402,F401  (adds sources/friday to sys.path)
from panels import extras as extras_module, friday_preview, monday_preview, wednesday  # noqa: E402
from panels.extras import fred_latest, number  # noqa: E402
from report.calculations import liquid_assets, per_share_count  # noqa: E402

ET = ZoneInfo("America/New_York")
CHECKS: list[dict] = []


def check(panel, key, label, status, value=None, reference=None, detail="", source=""):
    CHECKS.append({"panel": panel, "id": key, "label": label, "status": status, "value": value,
                   "reference": reference, "detail": detail, "source": source})


def compare(panel, key, label, value, reference, tolerance, *, relative=False, detail="", source="", warn_only=False):
    if value is None or reference is None:
        check(panel, key, label, "FAIL", value, reference, "missing value", source)
        return
    gap = abs(value - reference) / abs(reference) if relative and reference else abs(value - reference)
    ok = gap <= tolerance
    status = "PASS" if ok else "WARN" if warn_only else "FAIL"
    suffix = f"gap {gap:.2%}" if relative else f"gap {gap:,.4g}"
    check(panel, key, label, status, round(value, 6), round(reference, 6), (detail + " · " if detail else "") + suffix, source)


def parse_number(text: str | None):
    if text is None:
        return None
    cleaned = str(text).replace("≈", "").replace("$", "").replace(",", "").replace("×", "").replace("sats", "")
    cleaned = cleaned.replace("−", "-").replace("%", "").replace("+", "").strip().split(" ")[0]
    try:
        return float(cleaned)
    except ValueError:
        return None


def business_days(start: date, end: date) -> int:
    days, day = 0, start
    while day < end:
        day += timedelta(days=1)
        if day.weekday() < 5:
            days += 1
    return days


def freshness(panel, key, label, stamp, now, max_business_days, source):
    if not stamp:
        check(panel, key, label, "FAIL", None, None, "no timestamp", source)
        return
    day = datetime.fromisoformat(str(stamp)).astimezone(ET).date() if "T" in str(stamp) else date.fromisoformat(str(stamp)[:10])
    lag = business_days(day, now.date())
    status = "PASS" if lag <= max_business_days else "WARN" if lag <= max_business_days + 2 else "FAIL"
    check(panel, key, label, status, str(day), f"≤ {max_business_days} business days", f"{lag} business days old", source)


# ── Monday ──────────────────────────────────────────────────────────────────
def audit_monday(report, monday, extras, rows, now):
    strategy_btc = (extras.get("strategy") or {}).get("btc") or {}
    mstr_kpi = (extras.get("strategy") or {}).get("mstr") or {}
    strive = extras.get("strive") or {}
    views = {company.ticker: company for company in monday.view.companies}
    for company in report.companies:
        t, cur, prior = company.ticker, company.current, company.prior
        view, e = views[t], monday.extras[t]
        price, btc_price = company.stock_price, report.current_btc_price
        liquid = liquid_assets(cur)
        bitcoin = cur.btc_holdings * btc_price
        nav = bitcoin + liquid - cur.debt_principal - cur.preferred_claims
        shares = per_share_count(cur)  # Strategy basic A + B; Strive fully diluted, as its dashboard
        basis = "basic shares" if t == "MSTR" else "fully diluted shares"
        nav_ps = nav / shares
        compare("monday", f"{t}.sats", f"{t} sats per share", parse_number(view.bitcoin.value),
                cur.btc_holdings / shares * 1e8, 1, source=f"BTC held ÷ {basis}")
        compare("monday", f"{t}.nav_ps", f"{t} NAV per share", parse_number(view.nav_per_share), nav_ps, .006,
                source=f"(BTC × price + cash − debt − preferred claims) ÷ {basis}")
        compare("monday", f"{t}.price_nav", f"{t} price / NAV", parse_number(view.price_to_nav), price / nav_ps, .006,
                source="price ÷ NAV per share")
        if t == "MSTR":
            compare("monday", "MSTR.amplification", "MSTR amplification (×) vs strategy.com", e.amplification_x,
                    number(strategy_btc.get("amplification")), .005, source="bitcoinKpis.amplification (BTC reserve ÷ net BTC reserve)")
            compare("monday", "MSTR.amp_model", "MSTR amplification: 8-K balances vs strategy.com", bitcoin / nav,
                    number(strategy_btc.get("amplification")), .05, warn_only=True,
                    source="BTC value ÷ (BTC + cash − debt − preferred claims)",
                    detail="the weekly change uses this model; claims include accrued dividends, strategy.com uses notional")
        else:
            compare("monday", f"{t}.amplification", f"{t} amplification (×), Strive's formula", e.amplification_x,
                    1 + (cur.debt_principal + cur.preferred_claims) / bitcoin, .0005,
                    source="1 + (debt + SATA notional) ÷ BTC value")
            dashboard = (strive.get("dashboard_amplification") or {})
            compare("monday", "ASST.amp_dashboard", "ASST amplification vs Strive's dashboard ratio", e.amplification_pct,
                    number(dashboard.get("amplification_pct")), 1.0, warn_only=True,
                    source=f"strive.com dashboard (debt + SATA notional) ÷ BTC NAV, {dashboard.get('date') or '—'}",
                    detail="BTC price timing differs; a gap over 1 pp means different SATA shares or BTC held")
        raised = (e.common_capital or 0) + (e.preferred_capital or 0)
        compare("monday", f"{t}.raised", f"{t} raised = common + preferred", e.raised, raised, 1, source="ATM common + preferred")
        if t == "ASST" and prior.cash is not None and company.prior_securities_at_current_prices is not None:
            compare("monday", f"{t}.cash_change", f"{t} cash change", e.liquid_change,
                    liquid - (prior.cash + company.prior_securities_at_current_prices), 1,
                    source="cash this week − last week, plus STRC shares bought or sold at the current price",
                    detail="a move in STRC's price is not cash")
        elif e.dividends_stated:
            compare("monday", f"{t}.cash_change", f"{t} cash change vs reported balances", e.liquid_change,
                    liquid - liquid_assets(prior), monday_preview.RESERVE_ROUNDING, source="liquid assets this week − last week",
                    detail="follows the 8-K's stated dividends; the USD Reserve balance is rounded to $0.01B")
        else:
            compare("monday", f"{t}.cash_change", f"{t} cash change", e.liquid_change, liquid - liquid_assets(prior), 1,
                    source="liquid assets this week − last week")
        compare("monday", f"{t}.funding", f"{t} funding = raised − cash change", e.net_funding, raised - e.liquid_change, 1,
                source="waterfall arithmetic")
        if e.btc_cost is None:
            check("monday", f"{t}.btc_cost", f"{t} BTC (bitcoin cost)", "FAIL", None, None, "no cost and no estimate", "—")
        else:
            estimated = e.btc_cost_source.startswith("estimate")
            check("monday", f"{t}.btc_cost", f"{t} BTC (bitcoin cost)", "WARN" if estimated else "PASS", round(e.btc_cost), None,
                  ("estimated: add the week's 8-K 'Aggregate Purchase Price' to data/strategy-weekly-8k.json or redeploy "
                   "the filing worker" if t == "MSTR" else "estimated: Strive's dashboard has no purchase for the week")
                  if estimated else e.btc_cost_source, e.btc_cost_source)
            compare("monday", f"{t}.btc_divs", f"{t} BTC + Dividends = funding", e.btc_cost + e.dividends, e.net_funding, 1,
                    source="waterfall arithmetic")
        flows = monday_preview.funding_flows(e)
        if flows is not None:
            money_in, money_out = (sum(amount for _, amount, _ in side) for side in flows)
            compare("monday", f"{t}.in_out", f"{t} waterfall: money in = money out", money_in, money_out, 1,
                    source="gross issuance, buybacks, cash change, BTC and Dividends")
        if t == "MSTR" and e.stated_dividends is not None and e.dividends is not None:
            compare("monday", "MSTR.divs_8k", "MSTR Dividends vs 8-K dividends + interest", e.dividends, e.stated_dividends, 20e6,
                    warn_only=True, source="8-K: USD Reserve used for dividends and interest",
                    detail="the 8-K's figure" if e.dividends_stated else
                    "Dividends is net of interest earned on cash and the 8-K's $0.01B rounding (up to ~$20m)")
        if t == "MSTR":
            annual = number(strategy_btc.get("totalAnnualDividends"))
            compare("monday", "MSTR.btc_kpi", "MSTR BTC held vs strategy.com", cur.btc_holdings, number(strategy_btc.get("btcHoldings")),
                    0, source="api.strategy.com bitcoinKpis.btcHoldings", warn_only=True,
                    detail="strategy.com updates after each purchase; a newer purchase shows as a gap")
            kpi_debt = parse_number(mstr_kpi.get("debt"))
            compare("monday", "MSTR.debt_kpi", "MSTR debt (carried forward) vs strategy.com", cur.debt_principal / 1e6,
                    kpi_debt, .01, relative=True, source="api.strategy.com mstrKpiData.debt ($m)",
                    detail="debt is carried forward from the last reviewed reconciliation")
            cap, uf = parse_number(mstr_kpi.get("marketCap")), number(mstr_kpi.get("ufPrice"))
            if cap and uf:
                compare("monday", "MSTR.shares_kpi", "MSTR shares vs strategy.com market cap ÷ price",
                        cur.effective_common_shares, cap * 1e6 / uf, .002, relative=True, warn_only=True,
                        source="mstrKpiData.marketCap ÷ ufPrice (market cap rounded to $1m)",
                        detail="roll-forward misses non-ATM issuance such as employee awards")
            kpi_pref = parse_number(mstr_kpi.get("pref"))
            compare("monday", "MSTR.pref_kpi", "MSTR preferred claims vs strategy.com preferred notional", cur.preferred_claims / 1e6,
                    kpi_pref, .05, relative=True, source="mstrKpiData.pref ($m)",
                    detail="claims include accrued dividends and STRF's price floor; a new series would open a large gap")
            months = number(strategy_btc.get("usdMonthsOfDividends"))
            compare("monday", "MSTR.usd_cover", "MSTR USD cover months vs strategy.com", e.reserve_months, months, .01,
                    source="bitcoinKpis.usdMonthsOfDividends")
            compare("monday", "MSTR.coverage", "MSTR coverage years vs strategy.com", e.coverage_years,
                    number(strategy_btc.get("totalYearsOfCoverage")), .05, relative=True, warn_only=True,
                    source="bitcoinKpis.totalYearsOfCoverage", detail="BTC price timing differs")
            compare("monday", "MSTR.breakeven", "MSTR BTC break-even vs strategy.com", e.breakeven_pct,
                    number(strategy_btc.get("btcBreakevenArr")), .15, warn_only=True,
                    source="bitcoinKpis.btcBreakevenArr", detail="BTC price timing differs")
            if annual and months:
                reserve_months = liquid / (annual / 12)
                compare("monday", "MSTR.cover_formula", "MSTR (reserve + USD cash) ÷ monthly dividends", reserve_months, months, 1.0,
                        warn_only=True, source="8-K balances ÷ strategy.com annual dividends",
                        detail="8-K balance date vs strategy.com today")
        else:
            balance = company.balance_date if hasattr(company, "balance_date") else None
            balance = next((c.balance_date for c in report.companies if c.ticker == t), None)
            cash_row = next((row for row in strive.get("cash") or [] if row.get("date") == balance), None)
            share_row = next((row for row in strive.get("shares") or [] if row.get("date") == balance), None)
            if cash_row:
                compare("monday", "ASST.cash", "ASST cash vs Strive dashboard", cur.cash, number(cash_row.get("cash")), 1,
                        source="strive.com dashboard cashDebt")
                compare("monday", "ASST.strc_held", "ASST STRC held vs Strive dashboard", cur.marketable_securities,
                        number(cash_row.get("marketable_securities")), .01, relative=True, warn_only=True,
                        source="strive.com dashboard cashDebt", detail="filing fair value vs dashboard mark")
                compare("monday", "ASST.debt", "ASST debt vs Strive dashboard", cur.debt_principal, number(cash_row.get("debt")), 1,
                        source="strive.com dashboard cashDebt")
            else:
                check("monday", "ASST.cash", "ASST cash vs Strive dashboard", "WARN", None, None,
                      f"dashboard has no row dated {balance}", "strive.com dashboard")
            if share_row:
                compare("monday", "ASST.shares", "ASST Class A + B vs Strive dashboard", cur.effective_common_shares,
                        (number(share_row.get("class_a_common")) or 0) + (number(share_row.get("class_b_common")) or 0), 1,
                        source="strive.com dashboard shares")
                diluted = number(share_row.get("fully_diluted_shares"))
                compare("monday", "ASST.diluted_shares", "ASST per-share denominator vs Strive dashboard diluted shares",
                        cur.diluted_shares, diluted, 1, source="strive.com dashboard shares.fully_diluted_shares",
                        detail="8-K Assumed Fully Diluted Shares; NAV/share and BTC/share divide by it")
                notional = number((strive.get("dashboard_amplification") or {}).get("sata_notional"))
                if cash_row and diluted and notional:
                    # Strive's own Net Treasury Asset Value per share, from its dashboard's inputs at our BTC price.
                    dashboard_nav = (bitcoin + number(cash_row.get("cash")) + number(cash_row.get("marketable_securities"))
                                     - number(cash_row.get("debt")) - notional) / diluted
                    compare("monday", "ASST.nav_dashboard", "ASST NAV per share vs Strive's dashboard formula", nav_ps,
                            dashboard_nav, .002, relative=True,
                            source="(BTC × price + cash + securities − debt − preferred notional) ÷ fully diluted, strive.com inputs",
                            detail="STRC is marked live; preferred claims include certificate preferences and unpaid dividend accruals")
            trades = [row for row in strive.get("transactions") or [] if row.get("transaction_date") == balance]
            if trades:
                held = number(trades[0].get("total_btc_holdings"))
                compare("monday", "ASST.btc", "ASST BTC held vs Strive dashboard", cur.btc_holdings, held, 1,
                        source="strive.com dashboard transactions")
            period_start = (date.fromisoformat(balance) - timedelta(days=6)).isoformat() if balance else ""
            cost = sum(number(row.get("cost")) or 0 for row in strive.get("transactions") or []
                       if period_start <= (row.get("transaction_date") or "") <= (balance or "") and row.get("type", "").lower() != "sell")
            if cost and e.net_funding is not None:
                other = e.net_funding - cost
                status = "PASS" if -0.02 * cost <= other <= 0.25 * cost else "WARN"
                check("monday", "ASST.deployed_vs_cost", "ASST deployed vs BTC cost (rest = dividends, fees)", status,
                      round(e.net_funding), round(cost), f"other uses {other / 1e6:+.1f}m", "strive.com transactions cost")
            feed = strive.get("treasury_feed") or {}
            if feed.get("totalDividendCoverage"):
                compare("monday", "ASST.coverage_feed", "ASST coverage years vs Strive treasury feed", e.coverage_years,
                        number(feed["totalDividendCoverage"]), .06, relative=True, warn_only=True,
                        source="strive.com/api/treasury totalDividendCoverage", detail="BTC price timing differs")
            dash_months = number(((strive.get("cash") or [{}])[0]).get("dividend_reserve_months"))
            compare("monday", "ASST.cover", "ASST dividend reserve months vs dashboard", e.reserve_months, dash_months, 0,
                    source="strive.com dashboard")
        # Waterfall: the final bar is deployed funding (BTC plus dividends and other uses).
        check("monday", f"{t}.edition", f"{t} balance date", "PASS" if company.balance_date else "FAIL",
              company.balance_date, None, "", "SEC 8-K feed")
    latest = max(company.balance_date for company in report.companies)
    lag = (now.date() - date.fromisoformat(latest)).days
    check("monday", "edition_age", "Monday edition age", "PASS" if lag <= 9 else "WARN" if lag <= 13 else "FAIL",
          latest, "≤ 9 days", f"{lag} days since the newest balance date", "completeness gate")


# ── Wednesday ───────────────────────────────────────────────────────────────
def audit_wednesday(data, extras, now):
    strategy = (extras.get("strategy") or {}).get("preferreds") or {}
    strive = extras.get("strive") or {}
    heroes = data["heroes"]
    strc = heroes["STRC"]["item"]
    kpi = strategy.get("STRC") or {}
    compare("wednesday", "STRC.eff", "STRC effective yield = rate ÷ price", strc.effective,
            number(kpi.get("currentDividend")) * 100 / number(kpi.get("ufPrice")), .02,
            source="strategy.com strcKpiData currentDividend, ufPrice")
    compare("wednesday", "STRC.eff_kpi", "STRC effective yield vs strategy.com effYield", strc.effective,
            number(kpi.get("effYield")), .02, source="strcKpiData.effYield")
    for series in wednesday.REST:
        row = next(row for row in data["rest"] if row["item"].ticker == series)
        item, row_kpi = row["item"], strategy.get(series) or {}
        rate, price = number(row_kpi.get("currentDividend")), number(row_kpi.get("ufPrice"))
        compare("wednesday", f"{series}.eff", f"{series} effective yield = rate ÷ price", item.effective,
                rate * 100 / price if rate and price else None, .02, source=f"{series.lower()}KpiData currentDividend, ufPrice")
    for item in data["ladder"]:  # a price that isn't a current trade must be labelled, never spread
        if item.ticker == "SATA":
            continue
        spreads = (heroes.get(item.ticker) or next((r for r in data["rest"] if r["item"] is item), {})).get("spreads") or {}
        shown = any(value is not None for value in spreads.values())
        if item.quote == "live":
            status, detail = "PASS", f"quoted {item.as_of}"
        elif item.ticker in heroes or shown:
            status, detail = "FAIL", f"{item.quote} ({item.as_of}) but shown with spreads"
        else:  # STRE never trades (expected); a USD series going quiet is news
            status = "PASS" if item.quote == "no_trades" else "WARN"
            detail = f"{wednesday.quote_tag(item)}: labelled, spreads omitted"
        check("wednesday", f"{item.ticker}.quote", f"{item.ticker} price is a current trade", status,
              item.as_of, None, detail, "strategy.com timeStamp and volume")
    paid = sorted((row for row in strive.get("sata_dividends") or [] if row.get("status") == "paid"),
                  key=lambda row: row["payDate"])
    pending = sorted((row for row in strive.get("sata_dividends") or [] if row.get("status") != "paid"),
                     key=lambda row: row["payDate"])
    if paid:
        from panels.extras import sata_rate_from_daily
        last_pay = date.fromisoformat(paid[-1]["payDate"])
        rate = sata_rate_from_daily(number(paid[-1]["cashAmount"]), last_pay.year, last_pay.month)
        compare("wednesday", "SATA.rate", "SATA stated rate vs daily dividend × business days × 12", data["sata_rate"], rate, .05,
                source="strive.com preferredDividends and the federal business-day calendar")
        feed = strive.get("treasury_feed") or {}
        if feed.get("dividendRate"):
            compare("wednesday", "SATA.rate_feed", "SATA stated rate vs Strive treasury feed", data["sata_rate"],
                    number(feed["dividendRate"]) * 100, .001, source="strive.com/api/treasury dividendRate")
        change = next((row for row in pending if number(row["cashAmount"]) != number(paid[-1]["cashAmount"])), None)
        check("wednesday", "SATA.next_rate", "SATA announced next rate", "WARN" if change else "PASS",
              f"daily ${number(change['cashAmount']):.4f} from {change['payDate']}" if change else "unchanged",
              None, "a scheduled change will move the spread" if change else "pending payments match the current rate",
              "strive.com dashboard preferredDividends (pending)")
    for ticker, hero in heroes.items():
        for label, (_, level) in data["references"]:
            spread = hero["spreads"].get(label)
            expected = (hero["item"].effective - level) * 100 if hero["item"].effective is not None and level is not None else None
            compare("wednesday", f"{ticker}.spread.{label}", f"{ticker} spread over {label}", spread, expected, .5,
                    source="(effective yield − FRED level) × 100")
    adv = heroes["STRC"]["liquidity"].get("adv")
    compare("wednesday", "STRC.adv", "STRC 30-day $ volume vs strategy.com average volume", adv / 1e6 if adv else None,
            parse_number(kpi.get("averageVolume")), .15, relative=True, warn_only=True,
            source="Yahoo close × volume vs strcKpiData.averageVolume ($m)")
    for (label, code) in wednesday.BENCHMARKS:
        day, _ = fred_latest(extras, code)
        freshness("wednesday", f"fred.{code}", f"FRED {code} latest observation", day, now, 2, "fred.stlouisfed.org")
    for label, item in (data.get("live_rates") or {}).items():
        # The level is Treasury's close + the quote's move; the move itself must be a plausible day's move.
        check("wednesday", f"live.{label}", f"{label} = Treasury close + today's move", "PASS" if abs(item["move"]) <= .25 else "WARN",
              f"{item['move'] * 100:+.1f} bp", "|move| ≤ 25 bp", f"close {item['close_day']} {item['close']:.2f}%, {item['source']} "
              f"{item['quote']:.3f}% at {item['time']}", item["source"])
    ledger = data["ledger"]
    check("wednesday", "ledger.weeks", "Flow ledger has four complete filing weeks", "PASS" if len(ledger) == 4 else "FAIL",
          len(ledger), 4, "", "SEC 8-K feed")
    unpriced = [entry["week"] for entry in ledger if entry.get("asst") is None]
    check("wednesday", "ledger.asst_atm", "Flow ledger ASST ATM priced every week", "WARN" if unpriced else "PASS",
          len(ledger) - len(unpriced), len(ledger), ("no share change or saved VWAP: " + ", ".join(unpriced)) if unpriced else "",
          "8-K net share change × data/asst-vwap-<filed>.json")
    past = [day for day, *_ in data["calendar"] if date.fromisoformat(day) < now.date()]
    check("wednesday", "calendar.future", "Calendar lists only upcoming dates", "FAIL" if past else "PASS", len(past), 0, "", "strategy.com KPIs")
    cover = data["cover"]
    for ticker, item in cover.items():
        weeks = item["weeks"]
        status = "PASS" if len(weeks) >= 12 else "WARN" if len(weeks) >= 4 else "FAIL"
        check("wednesday", f"{ticker}.cover_weeks", f"{item['name']} USD cover weekly history", status, len(weeks), "12",
              f"{weeks[0][0] if weeks else '—'} to {weeks[-1][0] if weeks else '—'}", item["basis"])
    for ticker, hero in heroes.items():
        history = hero["history"]
        span = (date.fromisoformat(history[-1][0]) - date.fromisoformat(history[0][0])).days if len(history) > 1 else 0
        floor = wednesday.HISTORY_DAYS - 4  # the window may open on a weekend or holiday
        check("wednesday", f"{ticker}.history", f"{ticker} spread chart covers {wednesday.HISTORY_WEEKS} weeks",
              "PASS" if span >= floor else "WARN", f"{span} days", f"≥ {floor} days",
              f"{len(history)} closes from {history[0][0] if history else '—'}", "Yahoo closes, stated rate history, FRED 3M bill")


# ── Friday ──────────────────────────────────────────────────────────────────
def audit_friday(panel, derived, dataset, extras, now):
    weekly = derived["weekly"]
    closes = [close for _, close in weekly]
    if len(closes) >= 50:
        compare("friday", "sma50w", "50W SMA of Friday closes", derived["sma50w"], sum(closes[-50:]) / 50, .01,
                source="recomputed from the same Friday closes")
    # RSI via an exponential form (alpha = 1/14) seeded on the first difference.
    if len(closes) > 15:
        diffs = [b - a for a, b in zip(closes, closes[1:])]
        up = down = None
        for value in diffs:
            gain, loss = max(value, 0), max(-value, 0)
            up = gain if up is None else up + (gain - up) / 14
            down = loss if down is None else down + (loss - down) / 14
        rsi = 100 - 100 / (1 + up / down) if down else 100
        compare("friday", "rsi", "Weekly RSI(14) vs exponential form", derived["rsi"], rsi, 3, warn_only=True,
                source="independent smoothing; seeds differ slightly")
    onchain = extras.get("onchain") or {}
    price = (panel.get("header") or {}).get("btc", {}).get("price")
    if onchain.get("realized_price") and price:
        compare("friday", "mvrv", "MVRV vs BTC mark ÷ realized price", onchain.get("mvrv"), price / onchain["realized_price"], .06,
                relative=True, warn_only=True, source="Checkonchain realized price", detail="Checkonchain uses its daily close")
    ext = derived["extension"]
    zone, _ = friday_preview.zone(ext)
    check("friday", "zone", "200W zone matches its extension", "PASS" if zone == derived["zone"] else "FAIL",
          derived["zone"], zone, f"{ext:+.1f}% vs 200W" if ext is not None else "", "zone thresholds 0/50/100/150%")
    counted = {state: sum(1 for *_, s in derived["checklist"] if s == state) for state in ("BULL", "NEUTRAL", "BEAR")}
    check("friday", "tally", "Checklist tally equals its cells", "PASS" if counted == derived["tally"] else "FAIL",
          derived["tally"], counted, "", "derived")
    end = date.fromisoformat(str((panel.get("period") or {}).get("end"))[:10])
    today = now.date()
    last_friday = today - timedelta(days=(today.weekday() - 4) % 7)
    expected = last_friday if (today > last_friday or now.hour >= 16) else last_friday - timedelta(days=7)
    check("friday", "week", "Week shown is the latest completed Friday", "PASS" if end == expected else "WARN",
          str(end), str(expected), "rolls to the current week after 4:00 pm ET Friday", "exchange calendar")
    macro = derived["macro"]
    for key, label in (("dxy", "DXY"), ("tnx", "US 10Y"), ("gap", "Fed funds − 2Y")):
        rows = macro[key]
        freshness("friday", f"macro.{key}", f"{label} latest observation", rows[-1][0] if rows else None, now, 2,
                  "Yahoo" if key != "gap" else "FRED DFF, DGS2")
    for ticker, weeks in derived["turnover"].items():
        latest = weeks[-1]["pct"] if weeks else None
        # A missing value leaves a blank tile on the X image, so it fails like any other broken figure.
        why = "" if latest is not None else ("no share count (Monday balance inputs missing)"
                                             if not (derived.get("shares") or {}).get(ticker) else "no weekly volume")
        check("friday", f"turnover.{ticker}", f"{ticker} weekly turnover available", "PASS" if latest is not None else "FAIL",
              round(latest, 2) if latest is not None else None, None, why, "Yahoo volume ÷ shares")


def audit_friday_inputs(dataset, rows):
    """Friday's price/NAV tiles depend on Monday's balances. When those fail to load, the image draws '—'
    and the reason used to be swallowed; fail loudly and say why."""
    inputs = dataset.get("financial_inputs") or {}
    status = inputs.get("status")
    why = " · ".join(part for part in (inputs.get("notice"), inputs.get("error")) if part)
    check("friday", "inputs", "Monday balance inputs loaded for Friday",
          "PASS" if status == "current" else "WARN" if status in ("checkpoint", "retained") else "FAIL",
          status, "current", why, "friday.live_inputs")
    asst = (dataset.get("companies") or {}).get("ASST") or {}
    if asst:
        diluted = asst.get("nav_share_basis") == "fully diluted"
        check("friday", "ASST.nav_basis", "ASST NAV per fully diluted share, as Strive's dashboard", "PASS" if diluted else "FAIL",
              asst.get("nav_shares"), None, "" if diluted else f"basis: {asst.get('nav_share_basis') or 'missing'}",
              "8-K Assumed Fully Diluted Shares")
    values = {row["metric"]: row["value"] for row in rows}
    for company in ("MSTR", "ASST"):
        value = values.get(f"{company} price / NAV")
        drawn = bool(value) and value != "—"
        check("friday", f"{company}.price_nav", f"{company} price / NAV drawn on the image", "PASS" if drawn else "FAIL",
              value, None, "" if drawn else "blank tile: " + (why or "no NAV inputs"), "derived")


def audit_sources(extras, now):
    freshness("sources", "strategy", "strategy.com KPIs", (extras.get("strategy") or {}).get("as_of"), now, 1, "api.strategy.com")
    freshness("sources", "strive", "Strive dashboard", (extras.get("strive") or {}).get("as_of"), now, 1, "strive.com")
    freshness("sources", "onchain", "Checkonchain charts", (extras.get("onchain") or {}).get("as_of"), now, 2, "checkonchain.com")
    for symbol in ("STRC", "SATA", "BTC-USD", "DX-Y.NYB"):
        item = ((extras.get("yahoo") or {}).get(symbol)) or {}
        freshness("sources", f"yahoo.{symbol}", f"Yahoo {symbol}", item.get("as_of"), now, 1, "query1.finance.yahoo.com")
    calendar = extras.get("calendar") or {}
    upcoming = [day for day in calendar.get("fomc") or [] if day >= now.date().isoformat()]
    check("sources", "fomc", "Fed FOMC calendar parsed", "PASS" if upcoming else "FAIL", upcoming[0] if upcoming else None,
          None, f"{len(calendar.get('fomc') or [])} meetings", "federalreserve.gov")
    # The calendar shows confirmed earnings dates only, so an estimate is information, not a problem.
    for ticker, item in (calendar.get("earnings") or {}).items():
        check("sources", f"earnings.{ticker}", f"{ticker} next earnings date", "PASS",
              item.get("date") if item else None, None,
              "Nasdaq estimate, not shown; the calendar waits for the confirmed date" if item and item.get("estimated")
              else "" if item else "no date yet", "api.nasdaq.com")
    stale = extras.get("stale") or []
    # "markets" feeds only the extra-data test copies, so it can warn but never fail the run.
    status = "FAIL" if set(stale) - {"markets"} else "WARN" if stale else "PASS"
    check("sources", "snapshot", "No section fell back to the saved snapshot", status,
          ", ".join(stale) or "none", "none", "markets feeds the test copies only" if status == "WARN" else "", "panels.extras")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "previews")
    parser.add_argument("--strict", action="store_true", help="exit 1 when any check FAILs")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    now = datetime.now(ET)

    from report.current_prices import pull_current_prices
    from report.filing_monitor import load_monitor_snapshot
    from report.live_report import _load, _merged_filings, CHECKPOINT, resolve_complete_report
    from friday import metrics
    from friday.live_inputs import fetch_snapshot

    extras = extras_module.load_extras()
    try:
        prices = pull_current_prices()
    except Exception:
        from report.current_prices import load_current_prices
        prices = load_current_prices()
        check("sources", "quotes", "Live quotes refreshed", "WARN", None, None, "using saved quotes", "report.current_prices")
    feed = load_monitor_snapshot(force=True).feed or json.loads((ROOT / "data" / "latest-report-filings.json").read_text())
    result = resolve_complete_report(prices, feed)
    report = result.report
    rows = _merged_filings(feed, _load(CHECKPOINT))
    monday = monday_preview.build_preview(report, prices, feed, extras)
    audit_sources(extras, now)
    for change in result.heads_up:  # publishes; the WARN rides into the X Control Panel's heads-up
        check("monday", "MSTR.debt_change", "Strategy debt changed", "WARN", None, None, change, "api.strategy.com/btc/credit")

    def guarded(panel, step):
        try:
            step()
        except Exception as exc:  # report the failure as a check instead of stopping the audit
            check(panel, f"{panel}.error", f"{panel.title()} audit ran", "FAIL", None, None, f"{type(exc).__name__}: {exc}", "")

    guarded("monday", lambda: audit_monday(report, monday, extras, rows, now))
    guarded("wednesday", lambda: audit_wednesday(wednesday.build(extras, feed, monday), extras, now))

    def friday_step():
        dataset = fetch_snapshot()
        panel = metrics.compute_panel(dataset)
        derived = friday_preview.derive(panel, dataset, extras, feed)
        audit_friday(panel, derived, dataset, extras, now)
        audit_friday_inputs(dataset, friday_preview.audit_rows(panel, derived))
    guarded("friday", friday_step)

    summary = {status: sum(1 for item in CHECKS if item["status"] == status) for status in ("PASS", "WARN", "FAIL")}
    payload = {"generated_at": now.isoformat(), "summary": summary, "monday_notice": result.notice,
               "monday_heads_up": list(result.heads_up), "checks": CHECKS}
    (args.out / "checks.json").write_text(json.dumps(payload, indent=1, default=str), encoding="utf-8")
    width = max(len(item["label"]) for item in CHECKS)
    for item in CHECKS:
        print(f"{item['status']:4}  {item['panel']:9} {item['label']:<{width}}  {item['value']!s:>22}  {item['reference']!s:>22}  {item['detail']}")
    print(f"\n{summary}  →  {args.out / 'checks.json'}")
    if args.strict and summary["FAIL"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
