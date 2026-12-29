import { readFileSync } from "node:fs";
import { test, expect, type Page } from "@playwright/test";
async function openDemo(page: Page) {
  await page.goto("/");
  await page
    .getByRole("combobox", { name: "Experiment", exact: true })
    .selectOption({ label: "Refund eligibility" });
}
const nav = (page: Page, name: string) =>
  page.getByRole("navigation").getByRole("button", { name, exact: true });
test("comparison keyboard journey, ledger and export", async ({ page }) => {
  await openDemo(page);
  await expect(page.getByText("Regression detected")).toBeVisible();
  await page.screenshot({ path: "test-results/overview.png", fullPage: true });
  await nav(page, "Experiments").focus();
  await page.keyboard.press("Enter");
  await page.getByLabel("Filter changes").selectOption("regression");
  await page.getByLabel("Search case ID").fill("104");
  await expect(page.locator("tbody tr")).toHaveCount(1);
  const download = page.waitForEvent("download");
  await page.getByRole("link", { name: "CSV" }).click();
  expect((await download).suggestedFilename()).toBe("changes.csv");
  const row = page.getByRole("button", { name: "Inspect case S-104" });
  await row.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: /S-104/ })).toBeVisible();
  await expect(
    page.getByText("[REDACTED]", { exact: false }).first(),
  ).toBeVisible();
  await page.getByRole("button", { name: "Inspect ledger" }).press("Enter");
  await expect(page.getByText("0 → 0 (0)")).toBeVisible();
  await expect(page.getByText("pending", { exact: true })).toBeVisible();
  await expect(page.getByText("Matched simulation replay")).toBeVisible();
  await page.screenshot({ path: "test-results/ledger.png", fullPage: true });
  await page.getByText("Back to comparison").click();
  await expect(page).toHaveURL(/base=[a-f0-9-]{36}.*test=[a-f0-9-]{36}/);
  await expect(page.getByLabel("Search case ID")).toHaveValue("104");
  await expect(page.getByLabel("Filter changes")).toHaveValue("regression");
  await page.reload();
  await expect(page.locator("tbody tr")).toHaveCount(1);
});
test("masked evidence, error recovery, project isolation", async ({ page }) => {
  await openDemo(page);
  await expect(page.getByText("Regression detected")).toBeVisible();
  await nav(page, "Traces").click();
  await page.getByText("redact", { exact: true }).first().click();
  await expect(page.getByText("Masked evidence")).toBeVisible();
  await expect(page.locator("body")).not.toContainText("PID-765432");
  await nav(page, "Evaluations").click();
  await expect(page.getByText("exact decision").first()).toBeVisible();
  await page
    .getByLabel("Project", { exact: true })
    .selectOption({ label: "Empty sandbox" });
  await expect(page.getByText("No experiments yet")).toBeVisible();
  await page.route(
    "**/local/projects",
    (route) =>
      route.fulfill({ status: 503, json: { message: "Service unavailable" } }),
    { times: 1 },
  );
  await page.reload();
  await expect(
    page.getByRole("alert").filter({ hasText: "Service unavailable" }),
  ).toBeVisible();
  await page.getByText("Retry").click();
  await expect(page.getByText("No experiments yet")).toBeVisible();
});
test("dataset freeze, candidate run, policy validation and independent review", async ({
  page,
}) => {
  await openDemo(page);
  await expect(page.getByText("Regression detected")).toBeVisible();
  await nav(page, "Datasets").click();
  await page.getByLabel("Import text").fill("bad json");
  await page.getByText("Preview import").click();
  await expect(
    page.getByRole("alert").filter({ hasText: "Row 1" }),
  ).toBeVisible();
  const rows = readFileSync("../../datasets/refunds-dev-v1.jsonl", "utf8")
    .trim()
    .split(/\r?\n/)
    .slice(0, 5)
    .join("\n");
  await page
    .getByLabel("New dataset name")
    .fill("Browser import " + Date.now());
  await page.getByLabel("Import text").fill(rows);
  await page.getByText("Preview import").click();
  await expect(page.getByText("5 valid records")).toBeVisible();
  await page.getByText("Freeze version").click();
  await expect(page.getByText("Version 1 saved.")).toBeVisible();
  await nav(page, "Experiments").click();
  await expect(page.getByText("Regression detected")).toBeVisible();
  await page.getByRole("button", { name: "New run" }).click();
  const form = page
    .locator("form")
    .filter({ hasText: "Run a synthetic fixture" });
  await form.getByLabel("Dataset").selectOption({ label: "Refund decisions" });
  await form.getByLabel("Model").selectOption("fixture-candidate-v1");
  await form.getByText("Start run").click();
  await expect(form.getByText(/Run [a-f0-9]+ · complete/)).toBeVisible();
  await nav(page, "Guardrails").click();
  await page.getByText("Validate policy").click();
  await expect(page.getByText(/1 false positive/).first()).toBeVisible();
  await nav(page, "Human review").click();
  const card = page
    .locator("article")
    .filter({ hasText: "Choose label" })
    .first();
  const reviewer = page.getByLabel("Reviewer alias");
  for (const alias of ["amber", "jade", "indigo"]) {
    await reviewer.selectOption(alias);
    await expect(page.locator("article").first()).toBeVisible();
    if (await card.count()) break;
  }
  await expect(card).toBeVisible();
  const index = await card.evaluate((el) =>
    Array.from(document.querySelectorAll<Element>("article")).indexOf(el),
  );
  const target = page.locator("article").nth(index);
  await expect(target).not.toContainText("Grader verdict");
  await target.getByLabel("Label").selectOption("uncertain");
  await target.getByLabel("Reason").selectOption("evidence");
  await target.getByText("Save label").click();
  await expect(target).toContainText("Grader verdict");
  await expect(target).toContainText("Your label · uncertain");
});
test("mobile layout and dark theme", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openDemo(page);
  await expect(page.getByText("Regression detected")).toBeVisible();
  await page.getByLabel("Dark theme").click();
  await expect(page.locator("html")).toHaveClass("dark");
  await page.screenshot({ path: "test-results/mobile.png", fullPage: true });
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
  await page.getByLabel("Open menu").click();
  await expect(page.getByLabel("Close menu")).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByLabel("Open menu")).toBeFocused();
  await page.keyboard.press("Enter");
  await nav(page, "Agent inspector").click();
  await page.getByRole("button", { name: "Simulate" }).click();
  await expect(page.getByText("Tool timeline")).toBeVisible();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
});
test("CI release check opens the failing candidate case", async ({ page }) => {
  await openDemo(page);
  await expect(page.getByText("Regression detected")).toBeVisible();
  await nav(page, "Experiments").click();
  await page.getByRole("button", { name: "Run release check" }).click();
  const rule = page.getByRole("row").filter({ hasText: "policy_violations" });
  await expect(rule).toContainText("fail");
  await rule.getByRole("button", { name: "S-104" }).click();
  await expect(page.getByRole("heading", { name: /S-104/ })).toBeVisible();
  await page.getByText("Back to CI/CD").click();
  await expect(rule).toBeVisible();
  await page.screenshot({ path: "test-results/release.png", fullPage: true });
  await page.reload();
  await expect(rule).toContainText("S-104");
});

test("model limits, failure evidence and review boundary", async ({ page }) => {
  await openDemo(page);
  await nav(page, "Experiments").click();
  await page.getByText("Compare models against limits").click();
  await page.getByText("Assess models").click();
  await expect(page.getByText(/Unpriced calls/)).toBeVisible();
  await page.getByLabel("Optional fixture USD per call").fill("0.01");
  await page.getByText("Assess models").click();
  await expect(page.getByText(/fixture-v1 meets all limits/)).toBeVisible();
  await page.getByRole("button", { name: "Inspect case S-104" }).click();
  await expect(
    page.getByText("Refund claim conflicts with eligibility or confirmation"),
  ).toBeVisible();
  await page.getByText("Propose regression case").click();
  await page.getByRole("button", { name: /View .* proposal/ }).click();
  await expect(page.getByText("S-104 · needs confirmation")).toBeVisible();
  await page.getByText("Sanitised case").first().click();
  await page.screenshot({ path: "test-results/analysis.png", fullPage: true });
  const approve = page
    .getByRole("button", { name: "Approve and publish" })
    .first();
  if (await approve.count()) {
    page.once("dialog", (dialog) => dialog.dismiss());
    await approve.click();
    await expect(approve).toBeEnabled();
  }
  await page.getByText("Compare thresholds").click();
  await expect(page.getByText(/Misses 1 → 0/)).toBeVisible();
});
