// Dev helper: phone and desktop screenshots of the main screens, from the latest report.
// Run against a live stack after `npm run e2e`: node e2e/screens.mjs (writes test-results/).
import { chromium, devices } from "@playwright/test";

const base = process.env.E2E_BASE_URL ?? "http://127.0.0.1:5173";
const browser = await chromium.launch();

async function as(role, context) {
  const page = await (await browser.newContext(context)).newPage();
  await page.goto(base);
  await page.getByText("Development sign-in").click();
  await page.getByRole("button", { name: role, exact: true }).click();
  await page.getByRole("button", { name: "sign out" }).waitFor();
  return page;
}

const phone = devices["Pixel 7"];
const desktop = { viewport: { width: 1280, height: 900 } };

const employee = await as("Employee", phone);
await employee.waitForTimeout(800);
await employee.screenshot({ path: "test-results/phone-expenses.png", fullPage: true });
await employee.getByRole("button", { name: "New expense report" }).click();
await employee.getByLabel("Check by mail").check();
await employee.waitForTimeout(500);
await employee.screenshot({ path: "test-results/phone-new-report.png", fullPage: true });
// Leave no empty report behind.
await employee.getByRole("button", { name: "delete report" }).click();
await employee.getByRole("heading", { name: "My expense reports" }).waitFor();

const finance = await as("Finance", phone);
await finance.getByRole("link", { name: "Reports" }).click();
await finance.locator("tr", { hasText: "EXPORTED" }).filter({ hasText: "(2)" }).first().getByRole("link").click();
await finance.getByRole("heading", { name: "History" }).waitFor();
await finance.waitForTimeout(800);
await finance.screenshot({ path: "test-results/phone-review.png", fullPage: true });

const wide = await as("Finance", desktop);
await wide.goto(finance.url());
await wide.getByRole("heading", { name: "History" }).waitFor();
await wide.waitForTimeout(800);
await wide.screenshot({ path: "test-results/desktop-review.png", fullPage: true });

await browser.close();
console.log("saved test-results/phone-*.png and desktop-review.png");
