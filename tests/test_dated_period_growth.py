"""Strategy's QTD/YTD NAV/share growth at the prices of each date (price in time)."""
from dataclasses import replace
import unittest

from report.calculations import net_treasury_nav
from report.current_prices import load_current_prices
from report.live_report import resolve_live_report
from report.models import Snapshot
from report.period_growth import calculate_period_growth, get_period_growth
from report.presentation import build_report_view
from report.strategy_period_baselines import STRATEGY_DEC_31_2025_MARKS, strategy_period_baselines
from tests import test_quarter_rollover as rollover
from tests.test_quarter_rollover import _q4_feed, _q4_supplements


def _snapshot(btc, shares, liquid, debt, claims):
    return Snapshot(btc, shares, None, None, debt, claims, combined_liquid_assets=liquid)


class CalculatePeriodGrowthTests(unittest.TestCase):
    def test_dated_baseline_uses_its_own_btc_price_and_claims(self):
        current = _snapshot(100, 10, 0, 0, 0)
        at_current = _snapshot(100, 10, 0, 0, 500)
        at_dated = _snapshot(100, 10, 0, 0, 600)
        growth = calculate_period_growth(current, {"QTD": at_current, "YTD": at_current}, 50,
                                         {"YTD": (80, at_dated)})
        # QTD: constant prices, NAV 5,000 vs 4,500.
        self.assertAlmostEqual(growth["QTD"].nav_per_share_growth_pct, (5000 / 4500 - 1) * 100)
        self.assertFalse(growth["QTD"].dated_prices)
        # YTD: baseline at 80 and its dated claims, NAV 5,000 vs 7,400.
        self.assertAlmostEqual(growth["YTD"].nav_per_share_growth_pct, (5000 / 7400 - 1) * 100)
        self.assertTrue(growth["YTD"].dated_prices)
        # BTC/share does not depend on prices.
        self.assertEqual(growth["QTD"].btc_per_share_growth_pct, growth["YTD"].btc_per_share_growth_pct)

    def test_dated_snapshot_must_be_the_same_balance(self):
        with self.assertRaises(ValueError):
            calculate_period_growth(_snapshot(1, 10, 0, 0, 0), {"YTD": _snapshot(1, 10, 0, 0, 0)}, 50,
                                    {"YTD": (80, _snapshot(1, 11, 0, 0, 0))})

    def test_dec_31_2025_marks_reproduce_the_10k(self):
        marks = STRATEGY_DEC_31_2025_MARKS
        self.assertAlmostEqual(672_500 * marks["BTC-USD"], 58_854_028_000, delta=500_000)
        ytd = strategy_period_baselines(None, marks["EURUSD=X"])["YTD"]
        nav = net_treasury_nav(ytd, marks["BTC-USD"])
        self.assertAlmostEqual(nav / ytd.effective_common_shares, 143.61, places=2)


class LiveDatedGrowthTests(unittest.TestCase):
    """Reuses the Q4 rollover fixture: Strategy starts from its Sep 27 weekly balance."""

    setUp = rollover.QuarterRolloverTests.setUp

    def test_both_issuers_qtd_and_ytd_use_dated_prices(self):
        prices = load_current_prices()
        report = resolve_live_report(prices, _q4_feed()).report
        growth = get_period_growth(report, prices)
        self.assertTrue(growth["MSTR"]["QTD"].dated_prices and growth["MSTR"]["YTD"].dated_prices)
        self.assertTrue(growth["ASST"]["QTD"].dated_prices and growth["ASST"]["YTD"].dated_prices)

        strategy = next(c for c in report.companies if c.ticker == "MSTR")
        supplements = _q4_supplements()
        btc = supplements["comparison_btc_prices"]["2026-09-27"]
        fx = supplements["balance_marks"]["2026-09-27"]["EURUSD=X"]
        baseline = strategy.period_baselines[0][3]
        eur = supplements["balances"]["MSTR"]["2026-09-27"]["preferred_claims_eur"]
        dated = replace(baseline, preferred_claims=baseline.preferred_claims
                        - eur * prices["quotes"]["EURUSD=X"]["price"] + eur * fx)
        expected = ((net_treasury_nav(strategy.current, report.current_btc_price) / strategy.current.effective_common_shares)
                    / (net_treasury_nav(dated, btc) / baseline.effective_common_shares) - 1) * 100
        self.assertAlmostEqual(growth["MSTR"]["QTD"].nav_per_share_growth_pct, expected, places=6)

        view = build_report_view(report, prices=prices)
        self.assertEqual(view.nav_basis_note, "QTD/YTD NAV at each start date's prices")

        # Strive: its Sep 25 start at that edition's BTC price (the Strategy balance filed the same day)
        # and the STRC price its filing carried; its Dec 31, 2025 start at the year-end Coinbase price.
        from report.live_report import dated_btc_mark
        from report.strive_period_baselines import strive_period_baselines
        strive = next(c for c in report.companies if c.ticker == "ASST")
        qtd_day = next(entry[2] for entry in strive.period_baselines if entry[0] == "QTD")
        start = next(entry for entry in strive.period_baselines if entry[0] == "QTD")[4]
        self.assertEqual(start[0], dated_btc_mark("ASST", qtd_day, _q4_feed()["filings"], supplements))
        self.assertAlmostEqual(start[1].marketable_securities,
                               505_000 * supplements["balance_marks"][qtd_day]["STRC"])
        ytd = strive_period_baselines(None)["YTD"]
        shares = lambda s: s.diluted_shares or s.effective_common_shares
        expected = ((net_treasury_nav(strive.current, report.current_btc_price) / shares(strive.current))
                    / (net_treasury_nav(ytd, STRATEGY_DEC_31_2025_MARKS["BTC-USD"]) / shares(ytd)) - 1) * 100
        self.assertAlmostEqual(growth["ASST"]["YTD"].nav_per_share_growth_pct, expected, places=6)

    def test_missing_marks_fall_back_to_constant_prices(self):
        report = resolve_live_report(self.prices, _q4_feed()).report
        report = replace(report, companies=tuple(
            replace(c, period_baselines=tuple(entry[:4] for entry in c.period_baselines)) for c in report.companies))
        qtd = get_period_growth(report, self.prices)["MSTR"]["QTD"]
        self.assertFalse(qtd.dated_prices)

if __name__ == "__main__":
    unittest.main()
