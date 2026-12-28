import { describe, expect, it } from "vitest";
import { extractWeekly } from "../src/parser";
import strategy from "./fixtures/strategy-20260831.html?raw";
import strive from "./fixtures/strive-20260831.html?raw";
import strategyHoliday from "./fixtures/strategy-20260908.html?raw";
import striveHoliday from "./fixtures/strive-20260908.html?raw";
import strategyUsdCash from "./fixtures/strategy-20260921.html?raw";
import strategyQuarterEnd from "./fixtures/strategy-20261005.html?raw";
import strategyInterest from "./fixtures/strategy-20261221.html?raw";
import strategyNoTrades from "./fixtures/strategy-20261228.html?raw";
describe("Strategy's combined BTC Purchased / Sold column", () => {
  const table = (period: string, quantity: string, price: string, held = "855,000") => `<table>
    <tr><td>During Period ${period}</td></tr>
    <tr><td>BTC Purchased / Sold (1)</td><td>Aggregate<br/>Purchase / (Sale) Price (in millions) (2)</td><td>Average Purchase / (Sale) Price (2)</td><td>Aggregate BTC Holdings</td><td>Aggregate Purchase Price (in billions) (2)</td><td>Average Purchase Price (2)</td></tr>
    <tr><td>${quantity}</td><td>$</td><td>${price}</td><td>$</td><td>48,000</td><td>${held}</td><td>$</td><td>64.42</td><td>$</td><td>75,340</td></tr></table>`;
  const week = "December 28, 2026 to January 3, 2027";
  it("reads the Dec 28, 2026 filing's dashes as no purchases and no sales", () => {
    const result = extractWeekly(strategyNoTrades, "MSTR");
    expect(result.issues).toEqual([]); expect(result.missing).toEqual([]); expect(result.extractionValidated).toBe(true);
    expect(result.facts).toEqual({ weekly_btc_purchases: 0, weekly_btc_sales: 0, weekly_btc_cost_usd: 0,
      btc_holdings: 855000, btc_cost_basis_usd: 64420000000, btc_average_cost_usd: 75340,
      common_issued_shares: 4870765, common_issuance_proceeds_usd: 300000000, common_repurchased_shares: 0, common_repurchases_cash_usd: 0,
      usd_reserve_usd: 3640000000, usd_cash_usd: 1140000000, usd_reserve_dividends_interest_usd: 13600000 });
    expect(result.securities.STRC).toMatchObject({ repurchasedShares: 2477886, repurchaseCashUsd: 242600000 });
  });
  it("records a purchase with its cost, without claiming zero sales", () => {
    const { facts, issues } = extractWeekly(table(week, "500", "24.0"), "MSTR");
    expect(issues).toEqual([]);
    expect(facts).toMatchObject({ weekly_btc_purchases: 500, weekly_btc_cost_usd: 24000000, btc_holdings: 855000 });
    expect(facts).not.toHaveProperty("weekly_btc_sales");
  });
  it.each([["(500)", "(24.0)"], ["(500</td><td>)", "(24.0</td><td>)"]])("records %s as a sale, never as a purchase cost", (quantity, price) => {
    const { facts, issues } = extractWeekly(table(week, quantity, price), "MSTR");
    expect(issues).toEqual([]); expect(facts.weekly_btc_sales).toBe(500);
    expect(facts).not.toHaveProperty("weekly_btc_purchases"); expect(facts).not.toHaveProperty("weekly_btc_cost_usd");
  });
  it.each([["500", "(24.0)"], ["(500)", "24.0"], ["500", "-"], ["n/a", "24.0"]])("holds %s at %s for review", (quantity, price) => {
    const result = extractWeekly(table(week, quantity, price), "MSTR");
    expect(result.extractionValidated).toBe(false); expect(result.issues.join()).toMatch(/BTC activity:/);
  });
  it("adds up a quarter-end week reported in two parts", () => {
    const parts = (first: [string, string], second: [string, string]) => extractWeekly(
      table("December 28, 2026 to December 31, 2026", ...first, "854,000") + table("January 1, 2027 to January 3, 2027", ...second), "MSTR");
    const quiet = parts(["500", "24.0"], ["-", "-"]);
    expect(quiet.issues).toEqual([]); expect(quiet.facts).toMatchObject({ weekly_btc_purchases: 500, weekly_btc_cost_usd: 24000000, btc_holdings: 855000 });
    expect(quiet.facts).not.toHaveProperty("weekly_btc_sales");
    const both = parts(["500", "24.0"], ["(200)", "(9.6)"]);
    expect(both.issues).toEqual([]); expect(both.facts).toMatchObject({ weekly_btc_purchases: 500, weekly_btc_sales: 200, weekly_btc_cost_usd: 24000000 });
    expect(parts(["-", "-"], ["-", "-"]).facts).toMatchObject({ weekly_btc_purchases: 0, weekly_btc_sales: 0, weekly_btc_cost_usd: 0 });
  });
});
describe("actual SEC weekly HTML fixtures", () => {
  it("adds interest stated separately from dividends (Dec 21, 2026)", () => {
    const result = extractWeekly(strategyInterest, "MSTR");
    expect(result.extractionValidated).toBe(true);
    expect(result.facts).toMatchObject({ weekly_btc_purchases: 1500, weekly_btc_cost_usd: 68300000, btc_holdings: 855000, usd_reserve_dividends_interest_usd: 23300000 });
  });
  it("adds up a quarter-end week reported in two parts (Sep 28–30 and Oct 1–4)", () => {
    const result = extractWeekly(strategyQuarterEnd, "MSTR");
    expect(result.issues).toEqual([]); expect(result.missing).toEqual([]); expect(result.extractionValidated).toBe(true);
    expect(result.periodStart).toBe("2026-09-28"); expect(result.periodEnd).toBe("2026-10-04"); expect(result.balanceDate).toBe("2026-10-04");
    expect(result.facts).toEqual({ weekly_btc_purchases: 334, weekly_btc_cost_usd: 28700000,
      btc_holdings: 848000, btc_cost_basis_usd: 63970000000, btc_average_cost_usd: 75440.7,
      common_issued_shares: 92894, common_issuance_proceeds_usd: 15700000, common_repurchased_shares: 0, common_repurchases_cash_usd: 0,
      usd_reserve_usd: 4880000000, usd_cash_usd: 833400000, usd_reserve_dividends_interest_usd: 142500000 });
    expect(result.securities.STRC).toEqual({ issuedShares: 0, netIssuanceProceedsUsd: 0, repurchasedShares: 1773802, repurchaseCashUsd: 176300000 });
    for (const ticker of ["STRF", "STRK", "STRD"]) expect(result.securities[ticker]).toEqual({ issuedShares: 0, netIssuanceProceedsUsd: 0, repurchasedShares: 0, repurchaseCashUsd: 0 });
  });
  it("holds a two-part week for review when its parts do not join or one part's table is missing", () => {
    const gap = extractWeekly(strategyQuarterEnd.replaceAll("October 1, 2026", "October 2, 2026"), "MSTR");
    expect(gap.extractionValidated).toBe(false); expect(gap.issues).toContain("Multiple reporting periods require review");
    const last = strategyQuarterEnd.lastIndexOf("Shares Repurchased");
    const missing = extractWeekly(`${strategyQuarterEnd.slice(0, last)}Shares Withheld${strategyQuarterEnd.slice(last + "Shares Repurchased".length)}`, "MSTR");
    expect(missing.extractionValidated).toBe(false); expect(missing.issues).toContain("Repurchase table missing for part of the reporting period");
  });
  it("extracts Strategy's holiday zero-ATM and zero-BTC disclosure with approximate ending holdings", () => {
    const result = extractWeekly(strategyHoliday, "MSTR");
    expect(result.issues).toEqual([]); expect(result.missing).toEqual([]); expect(result.extractionValidated).toBe(true);
    expect(result.periodStart).toBe("2026-08-31"); expect(result.balanceDate).toBe("2026-09-07");
    expect(result.facts).toMatchObject({ btc_holdings: 845050, weekly_btc_purchases: 0, weekly_btc_sales: 0,
      common_issued_shares: 0, common_issuance_proceeds_usd: 0, usd_reserve_usd: 5100000000, usd_cash_usd: 1440000000,
      btc_cost_basis_usd: 63730000000, btc_average_cost_usd: 75412 });
    for (const ticker of ["MSTR", "STRC", "STRF", "STRK", "STRD"]) expect(result.securities[ticker]).toMatchObject({ issuedShares: 0, netIssuanceProceedsUsd: 0 });
    expect(result.securities.STRC).toMatchObject({ repurchasedShares: 1810885, repurchaseCashUsd: 176300000 });
    expect(result.facts).not.toHaveProperty("effective_common_shares");
  });
  it("extracts Strive's actual holiday report and keeps both dated balances reconciled", () => {
    const result = extractWeekly(striveHoliday, "ASST");
    expect(result.issues).toEqual([]); expect(result.missing).toEqual([]); expect(result.extractionValidated).toBe(true);
    expect(result.priorBalanceDate).toBe("2026-08-28"); expect(result.balanceDate).toBe("2026-09-04");
    expect(result.facts).toMatchObject({ btc_holdings: 24531, weekly_btc_purchases: 1375 });
    expect(result.priorFacts).toMatchObject({ btc_holdings: 23156, effective_common_shares: 93262570 });
    expect(result.facts).not.toHaveProperty("weekly_btc_sales");
  });
  it("extracts Strategy holdings and both issuance and repurchase tables", () => {
    const result = extractWeekly(strategy, "MSTR");
    expect(result.issues).toEqual([]); expect(result.missing).toEqual([]);
    expect(result.extractionValidated).toBe(true);
    expect(result.periodStart).toBe("2026-08-24"); expect(result.balanceDate).toBe("2026-08-30");
    expect(result.facts).toMatchObject({ btc_holdings: 845050, weekly_btc_purchases: 4603,
      common_issued_shares: 4531421, common_issuance_proceeds_usd: 602800000,
      common_repurchased_shares: 0, common_repurchases_cash_usd: 0, usd_reserve_usd: 5100000000, usd_cash_usd: 1610000000 });
    expect(result.securities.STRC).toEqual({ issuedShares: 0, netIssuanceProceedsUsd: 0, repurchasedShares: 1557177, repurchaseCashUsd: 151800000 });
    expect(result.facts).toMatchObject({ weekly_btc_cost_usd: 369700000, btc_cost_basis_usd: 63730000000, btc_average_cost_usd: 75412 });
    expect(result.facts).not.toHaveProperty("usd_reserve_dividends_interest_usd");
    expect(result.facts).not.toHaveProperty("effective_common_shares");
    expect(result.facts).not.toHaveProperty("debt");
  });
  it("extracts the bitcoin cost and the USD Reserve's dividend and interest use", () => {
    const result = extractWeekly(strategyUsdCash, "MSTR");
    expect(result.issues).toEqual([]); expect(result.missing).toEqual([]); expect(result.extractionValidated).toBe(true);
    expect(result.periodStart).toBe("2026-09-14"); expect(result.balanceDate).toBe("2026-09-20");
    expect(result.facts).toMatchObject({ btc_holdings: 846000, weekly_btc_purchases: 950, weekly_btc_cost_usd: 75700000,
      usd_reserve_usd: 5040000000, usd_cash_usd: 1050000000, usd_reserve_dividends_interest_usd: 57400000,
      btc_cost_basis_usd: 63800000000, btc_average_cost_usd: 75416 });
    expect(result.securities.STRC).toMatchObject({ repurchasedShares: 1771238, repurchaseCashUsd: 174000000 });
  });
  it("extracts Strive balance endpoints and reconciles A+B and diluted shares", () => {
    const result = extractWeekly(strive, "ASST");
    expect(result.issues).toEqual([]); expect(result.missing).toEqual([]);
    expect(result.extractionValidated).toBe(true);
    expect(result.priorBalanceDate).toBe("2026-08-21"); expect(result.balanceDate).toBe("2026-08-28");
    expect(result.facts).toMatchObject({ btc_holdings: 23156, weekly_btc_purchases: 1800, cash_and_equivalents_usd: 183500000,
      effective_common_shares: 93262570, assumed_diluted_shares: 96523351, held_strc_shares: 505000,
      sata_shares: 9073914, net_common_shares_change: 3579147, net_sata_shares_change: 803099 });
    expect(result.priorFacts).toMatchObject({ btc_holdings: 21356, effective_common_shares: 89683423 });
    expect(result.facts).not.toHaveProperty("common_issuance_proceeds_usd");
  });
  it("rejects conflicting financial columns instead of publishing them", () => {
    const result = extractWeekly(strive.replaceAll("93,262,570", "94,262,570"), "ASST");
    expect(result.extractionValidated).toBe(false);
    expect(result.issues.some(issue => issue.includes("reconcile"))).toBe(true);
  });
  it("never turns missing or changed table headers into zero activity", () => {
    const result = extractWeekly(strategy.replaceAll("Shares Sold", "New different heading"), "MSTR");
    expect(result.extractionValidated).toBe(false);
    expect(result.missing).toContain("common_issued_shares");
    expect(result.facts).not.toHaveProperty("common_issued_shares");
  });
  it("flags nonweekly filings without inventing facts", () => {
    const result = extractWeekly("<html><p>Item 5.02. New director appointed.</p></html>", "ASST");
    expect(result.extractionValidated).toBe(false); expect(result.facts).toEqual({});
  });
});
