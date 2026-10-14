import { expect, test, type Browser, type BrowserContextOptions, type Page } from "@playwright/test";

// The sample identities from .env.example (DEV_AUTH_TOKENS).
const EMPLOYEE_ID = "11111111-1111-4111-8111-111111111111";
const APPROVER_ID = "44444444-4444-4444-8444-444444444444";

/** A tiny valid PNG plus random trailing bytes, so every run uploads a new file (the same
 * file twice would be a definite duplicate). Decoders ignore data after IEND. */
function receiptPng(): Buffer {
  const png = Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGD4DwABBAEAX+XDSwAAAABJRU5ErkJggg==",
    "base64",
  );
  return Buffer.concat([png, Buffer.from(`e2e-${Date.now()}-${Math.random()}`)]);
}

async function signIn(
  browser: Browser,
  role: "Employee" | "Approver" | "Admin" | "Finance",
  options: BrowserContextOptions,
): Promise<Page> {
  const page = await (await browser.newContext(options)).newPage();
  await page.goto("/");
  await page.getByText("Development sign-in").click();
  await page.getByRole("button", { name: role, exact: true }).click();
  await expect(page.getByRole("button", { name: "sign out" })).toBeVisible();
  return page;
}

/** Fill the fields the mock extraction leaves open and confirm what it read. */
async function completeExpense(page: Page, purpose: string) {
  await expect(page.getByRole("heading", { name: "Expense", exact: true })).toBeVisible({ timeout: 60_000 });
  await expect(page.getByLabel("Merchant")).not.toHaveValue("");
  await page.getByLabel("Category").selectOption({ label: "Meals" });
  await page.getByLabel("Business purpose").fill(purpose);
  await page.getByRole("button", { name: "Save" }).click();
  for (let i = 0; i < 3; i += 1) {
    const confirm = page.getByRole("button", { name: "confirm" }).first();
    if (!(await confirm.isVisible())) break;
    await confirm.click();
    await page.waitForTimeout(300);
  }
  await expect(page.getByText("READY", { exact: true }).first()).toBeVisible();
}

test("expense report from receipts to export through the UI", async ({ browser }, testInfo) => {
  const options = testInfo.project.use as BrowserContextOptions;

  // --- admin: category, approver, policy -------------------------------------------------
  const admin = await signIn(browser, "Admin", options);
  await admin.getByRole("link", { name: "Categories" }).click();
  await expect(admin.getByRole("heading", { name: "Categories", exact: true })).toBeVisible();
  if (!(await admin.getByText("MEALS", { exact: true }).first().isVisible())) {
    await admin.getByLabel("Code").fill("MEALS");
    await admin.getByLabel("Name", { exact: true }).fill("Meals");
    await admin.getByLabel("Description").fill("Restaurants, cafes, client lunches");
    await admin.getByRole("button", { name: "Create" }).click();
    await expect(admin.getByText("MEALS", { exact: true }).first()).toBeVisible();
  }
  await admin.getByRole("link", { name: "Approvers" }).click();
  await admin.getByLabel("Employee user ID").fill(EMPLOYEE_ID);
  await admin.getByLabel("Approver user ID").fill(APPROVER_ID);
  await admin.getByRole("button", { name: "Assign" }).click();
  await expect(admin.getByText(EMPLOYEE_ID).first()).toBeVisible();
  await admin.getByRole("link", { name: "Policies" }).click();
  await expect(admin.getByRole("heading", { name: "Policy versions" })).toBeVisible();
  if (!(await admin.getByText("ACTIVE", { exact: true }).first().isVisible())) {
    await admin.getByRole("button", { name: "Create draft version" }).click();
    await admin.getByRole("button", { name: "activate" }).first().click();
    await expect(admin.getByText("ACTIVE", { exact: true }).first()).toBeVisible();
  }

  // --- employee: first receipt on its own, then a report with a second one ----------------
  const employee = await signIn(browser, "Employee", options);
  await employee.getByLabel(/Add a receipt/).setInputFiles({
    name: "lunch.png",
    mimeType: "image/png",
    buffer: receiptPng(),
  });
  await completeExpense(employee, "Client lunch (e2e)");
  await employee.getByRole("button", { name: "Add to a new report" }).click();
  await expect(employee.getByRole("button", { name: "Submit report for approval" })).toBeDisabled();
  await expect(employee.getByText("Choose how you want to be reimbursed.")).toBeVisible();

  await employee.getByLabel("Zelle", { exact: true }).check();
  await employee.getByLabel("Zelle email or US mobile number").fill("alex@example.com");
  await employee.getByRole("button", { name: "Save payment details" }).click();
  await expect(employee.getByText("Zelle to alex@example.com")).toBeVisible();

  // A second expense uploaded straight into the report still needs completing.
  await employee.getByLabel(/Upload a receipt into this report/).setInputFiles({
    name: "dinner.png",
    mimeType: "image/png",
    buffer: receiptPng(),
  });
  await expect(employee.getByText("Expenses (2)")).toBeVisible({ timeout: 60_000 });
  await expect(employee.getByText("Complete every expense first.")).toBeVisible();
  const reportUrl = employee.url();
  await employee.getByText("NEEDS INFO").first().locator("xpath=ancestor::tr").getByRole("link").click();
  await completeExpense(employee, "Team dinner (e2e)");
  await employee.goto(reportUrl);

  await employee.getByRole("button", { name: "Submit report for approval" }).click();
  await expect(employee.getByText("PENDING APPROVAL").first()).toBeVisible();
  await expect(employee.getByText("2 expenses")).toBeVisible();

  // --- approver: whole report, per-expense evidence, method only --------------------------
  const approver = await signIn(browser, "Approver", options);
  await expect(approver.getByRole("heading", { name: "Waiting for my approval" })).toBeVisible();
  await approver.goto(reportUrl);
  await expect(approver.getByRole("heading", { name: /Your decision on the whole report/ })).toBeVisible();
  await expect(approver.getByText("Reimbursement: Zelle")).toBeVisible();
  await expect(approver.getByText("alex@example.com")).toHaveCount(0);
  await expect(approver.getByRole("img", { name: "Receipt" })).toBeVisible();
  await approver.getByRole("button", { name: "review" }).last().click();
  await expect(approver.getByRole("heading", { name: "Checks" })).toBeVisible();
  await approver.getByLabel("Comment or question").fill("Fine, client visit.");
  await approver.getByRole("button", { name: "Approve", exact: true }).click();
  await expect(approver.getByText(/approve: Fine, client visit\./)).toBeVisible();

  // --- finance: its step if policy asked for one, then the mock export ---------------------
  // The mock receipt is dated months ago, so the sample policy's age rule fails and the
  // report also needs finance: the two-step path.
  const finance = await signIn(browser, "Finance", options);
  await finance.goto(reportUrl);
  await expect(finance.getByRole("heading", { name: "History" })).toBeVisible();
  await expect(finance.getByText("Zelle to alex@example.com")).toBeVisible();
  if (await finance.getByRole("heading", { name: /finance step/ }).isVisible()) {
    await finance.getByLabel("Comment or question").fill("Late receipts accepted.");
    await finance.getByRole("button", { name: "Approve", exact: true }).click();
    await expect(finance.getByRole("heading", { name: /Your decision/ })).toHaveCount(0);
  }
  await expect(async () => {
    await finance.reload();
    await expect(finance.getByText("EXPORTED", { exact: true }).first()).toBeVisible({ timeout: 2_000 });
  }).toPass({ timeout: 60_000 });
  await expect(finance.getByText(/^MOCK-/)).toBeVisible();
});
