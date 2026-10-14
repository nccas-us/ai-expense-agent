// Dev helper: screenshots of the latest claim's review screen and the employee's draft.
// Run against a live stack: node e2e/screens.mjs  (writes into test-results/, gitignored)
import { chromium } from "@playwright/test";

const base = process.env.E2E_BASE_URL ?? "http://127.0.0.1:5173";
const browser = await chromium.launch();

async function as(role) {
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
  await page.goto(base);
  await page.getByRole("button", { name: role, exact: true }).click();
  await page.getByRole("button", { name: "sign out" }).waitFor();
  return page;
}

const finance = await as("Finance");
await finance.getByRole("link", { name: "Claims" }).click();
await finance.getByRole("link").filter({ hasText: "Mock Merchant" }).first().click();
await finance.getByRole("heading", { name: "History" }).waitFor();
await finance.waitForTimeout(800);
await finance.screenshot({ path: "test-results/claim-review.png", fullPage: true });

const employee = await as("Employee");
await employee.getByRole("link").filter({ hasText: "Mock Merchant" }).first().click();
await employee.getByRole("heading", { name: "Expense" }).waitFor();
await employee.waitForTimeout(800);
await employee.screenshot({ path: "test-results/draft.png", fullPage: true });

await browser.close();
console.log("saved test-results/claim-review.png and test-results/draft.png");
