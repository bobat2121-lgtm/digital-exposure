"""Offline tests for the default three-report page: routing, and each report's
web layout rendered end to end from real offline data (saved snapshot,
committed filings, demo Friday week)."""
from functools import lru_cache
from io import BytesIO
import json
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

from PIL import Image
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "sources" / "friday") not in sys.path:
    sys.path.insert(0, str(ROOT / "sources" / "friday"))

import panels_page  # noqa: E402

APP = ROOT / "app.py"


def in_order(node):
    """Every element under ``node`` as (type, label), in page order."""
    rows = [(getattr(node, "type", None), getattr(node, "label", None))]
    for key in sorted(getattr(node, "children", None) or {}):
        rows += in_order(node.children[key])
    return rows


def tiny_png():
    buffer = BytesIO()
    Image.new("RGB", (2, 2), "#000").save(buffer, format="PNG")
    return buffer.getvalue()


@lru_cache(maxsize=1)
def offline_reports():
    from friday import data as friday_data, metrics
    from panels import extras as extras_module, friday_preview, monday_preview, wednesday
    from report.current_prices import load_current_prices
    from report.live_report import resolve_complete_report
    extras = extras_module.load_extras(offline=True)
    prices = load_current_prices()
    feed = json.loads((ROOT / "data" / "latest-report-filings.json").read_text())
    preview = monday_preview.build_preview(resolve_complete_report(prices, feed).report, prices, feed, extras)
    data = wednesday.build(extras, feed, preview)
    demo = friday_data.load_demo()
    panel = metrics.compute_panel(demo)
    derived = friday_preview.derive(panel, demo, extras, feed)
    common = {"notices": []}
    return {
        "_extras": {"stale": []},
        "monday_report": {**common, "preview": preview, "audit": monday_preview.audit_rows(preview),
                          "notes": monday_preview.notes(preview)},
        "wednesday_report": {**common, "data": data, "audit": wednesday.audit_rows(data), "notes": wednesday.notes(data, True)},
        "friday_report": {**common, "panel": panel, "derived": derived, "stale": (), "audit": friday_preview.audit_rows(panel, derived),
                          "notes": friday_preview.notes(panel, derived, (), True)},
    }


class PanelsPageTests(TestCase):
    def setUp(self):
        self.calls = {}
        for name, value in offline_reports().items():
            patcher = patch.object(panels_page, name, return_value=value)
            self.calls[name] = patcher.start()
            self.addCleanup(patcher.stop)

    def app(self, query=None):
        app = AppTest.from_file(str(APP), default_timeout=60)
        app.query_params.update(query or {})
        return app.run()

    def assert_report(self, app):
        self.assertEqual(len(app.exception), 0, [item.message for item in app.exception])
        # Expanders with an icon come back from AppTest as status blocks.
        self.assertEqual([block.label for block in app.status], ["Formulas", "Sources, notes and audit values"])
        self.assertEqual(len(app.get("download_button")), 1)
        # The X image download closes the tab, after the formulas and sources.
        order = in_order(app.main)
        self.assertLess(order.index(("status", "Sources, notes and audit values")),
                        order.index(("download_button", "Download X image")))
        # One switch for the style (Bloomberg or Broadsheet); no other selectors or test toggles.
        self.assertEqual(len(app.segmented_control), 1)
        self.assertEqual(list(app.segmented_control[0].options), ["Bloomberg", "Broadsheet"])
        self.assertEqual(len(app.toggle), 0)

    def test_a_long_idle_price_copy_waits_for_its_refresh(self):
        # Dec 7, 2026: the first view after an idle morning showed 8:40 am stock quotes beside a live BTC price.
        from report.current_prices import load_current_prices
        old, fresh = load_current_prices(), {**load_current_prices(), "fetched_at": "later"}
        calls = []

        def live(name, *, block=False):
            calls.append(block)
            return (fresh, 2.0) if block else (old, panels_page.STALE_QUOTES + 1)

        with patch.object(panels_page, "_live", side_effect=live):
            value, notice = panels_page._prices()
        self.assertEqual((calls, value["fetched_at"], notice), ([False, True], "later", ""))
        # Still stale after the wait (the refresh failed or is slow): the saved copy, labelled.
        with patch.object(panels_page, "_live", return_value=(old, panels_page.STALE_QUOTES + 1)):
            value, notice = panels_page._prices()
        self.assertTrue(notice.startswith("Saved quotes (price refresh unavailable"))

    def test_default_opens_monday_only(self):
        app = self.app()
        self.assert_report(app)
        self.assertEqual([tab.label for tab in app.tabs], list(panels_page.TABS.values()))
        self.calls["monday_report"].assert_called_once_with()
        self.calls["wednesday_report"].assert_not_called()
        self.calls["friday_report"].assert_not_called()
        self.assertEqual(app.query_params["report"], ["monday"])
        self.assertEqual(app.query_params["style"], ["bloomberg"])
        self.assertEqual(app.segmented_control[0].value, "Bloomberg")

    def test_each_report_renders_its_web_layout(self):
        for report in ("wednesday", "friday"):
            with self.subTest(report=report):
                app = self.app({"report": report})
                self.assert_report(app)
                self.calls[f"{report}_report"].assert_called()
                self.assertEqual(app.query_params["report"], [report])
        self.calls["monday_report"].assert_not_called()

    def test_style_link_opens_broadsheet(self):
        app = self.app({"style": "broadsheet", "report": "friday"})
        self.assert_report(app)
        self.calls["friday_report"].assert_called_once_with()
        self.assertEqual(app.segmented_control[0].value, "Broadsheet")
        self.assertEqual(app.query_params["style"], ["broadsheet"])

    def test_switching_style_rerenders_in_that_style(self):
        app = self.app()
        app.segmented_control[0].set_value("Broadsheet").run()
        self.assert_report(app)
        self.calls["monday_report"].assert_called_with()
        self.assertEqual(app.query_params["style"], ["broadsheet"])
        self.assertEqual(app.segmented_control[0].value, "Broadsheet")

    def test_retired_options_leave_shared_links(self):
        app = self.app({"report": "sunday", "theme": "vapor", "layout": "b", "extra": "1", "style": "neon"})
        self.assert_report(app)
        self.calls["monday_report"].assert_called_once_with()
        self.assertEqual(app.query_params["report"], ["monday"])
        for retired in ("theme", "layout", "extra"):
            self.assertNotIn(retired, app.query_params)
        self.assertEqual(app.query_params["style"], ["bloomberg"])  # an unknown style falls back to the default

    def test_classic_link_keeps_the_detailed_reports(self):
        with patch("monday_page.render") as monday:
            app = self.app({"classic": "1"})
        self.assertEqual(len(app.exception), 0, [item.message for item in app.exception])
        monday.assert_called_once_with()
        self.calls["monday_report"].assert_not_called()


class XImageTests(TestCase):
    """The X image is drawn on demand, when downloaded or previewed, in the chosen style."""

    def test_each_report_draws_in_both_styles_and_monday_reprices(self):
        reports = offline_reports()
        preview = reports["monday_report"]["preview"]
        with patch.object(panels_page, "_monday", return_value=(preview, None, False)) as monday, \
             patch.object(panels_page, "wednesday_report", return_value=reports["wednesday_report"]) as wednesday, \
             patch.object(panels_page, "friday_report", return_value=reports["friday_report"]):
            for name in ("Monday", "Wednesday", "Friday"):
                for style in ("bloomberg", "broadsheet"):
                    with self.subTest(name=name, style=style):
                        with Image.open(BytesIO(panels_page.x_image(name, style))) as image:
                            self.assertEqual(image.width, 1440)
        monday.assert_called_with(fresh=True)  # prices as of the click
        wednesday.assert_called_with(fresh=True)  # the 3M bill and 10Y as of the click


class FormulaListTests(TestCase):
    def test_every_report_lists_its_formulas(self):
        from panels import web
        for sections in (web.MONDAY_FORMULAS, web.WEDNESDAY_FORMULAS, web.FRIDAY_FORMULAS):
            items = [item for _, entries in sections for item in entries]
            self.assertGreaterEqual(len(items), 8)
            self.assertTrue(all(term and text for term, text in items))
        terms = {term for _, entries in web.MONDAY_FORMULAS for term, _ in entries}
        self.assertTrue({"Amplification, Strategy", "Amplification, Strive", "BTC", "Dividends"} <= terms)


class BtcChartTests(TestCase):
    def test_web_btc_chart_shows_four_years(self):
        from panels import web
        report = offline_reports()["friday_report"]
        frame = web._btc_frame(report["panel"], report["derived"])
        span = frame["date"].max() - frame["date"].min()
        self.assertLessEqual(span.days, 4 * 366)
        self.assertGreaterEqual(span.days, 4 * 365 - 7)
        # Every line spans the window: the SMAs come from the full history, not the window.
        self.assertEqual(set(frame["series"]), {"BTC", "200W SMA", "50W SMA", "Realized"})
        sma = frame[frame["series"] == "200W SMA"]
        self.assertEqual(sma["date"].min(), frame["date"].min())

    def test_log_ticks_fit_the_data(self):
        from panels import web
        self.assertEqual(web._log_ticks(14_800, 132_000), ([10_000, 200_000], [10_000, 20_000, 50_000, 100_000, 200_000]))
        self.assertEqual(web._log_ticks(20_000, 100_000), ([20_000, 100_000], [20_000, 50_000, 100_000]))
