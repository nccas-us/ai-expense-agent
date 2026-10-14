import { expect, test, type Browser, type Page } from "@playwright/test";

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

async function signIn(browser: Browser, role: "Employee" | "Approver" | "Admin" | "Finance"): Promise<Page> {
  const page = await (await browser.newContext()).newPage();
  await page.goto("/");
  await page.getByRole("button", { name: role, exact: true }).click();
  await expect(page.getByRole("button", { name: "sign out" })).toBeVisible();
  return page;
}

test("receipt to exported claim through the UI", async ({ browser }) => {
  // --- admin: category, approver, policy -------------------------------------------------
  const admin = await signIn(browser, "Admin");
  await admin.getByRole("link", { name: "Categories" }).click();
  await expect(admin.getByRole("heading", { name: "Categories" })).toBeVisible();
  if (!(await admin.getByRole("cell", { name: "MEALS", exact: true }).isVisible())) {
    await admin.getByLabel("Code").fill("MEALS");
    await admin.getByLabel("Name", { exact: true }).fill("Meals");
    await admin.getByLabel("Description").fill("Restaurants, cafes, client lunches");
    await admin.getByRole("button", { name: "Create" }).click();
    await expect(admin.getByRole("cell", { name: "MEALS", exact: true })).toBeVisible();
  }

  await admin.getByRole("link", { name: "Approvers" }).click();
  await admin.getByLabel("Employee user ID").fill(EMPLOYEE_ID);
  await admin.getByLabel("Approver user ID").fill(APPROVER_ID);
  await admin.getByRole("button", { name: "Assign" }).click();
  await expect(admin.getByRole("cell", { name: EMPLOYEE_ID })).toBeVisible();

  await admin.getByRole("link", { name: "Policies" }).click();
  await expect(admin.getByRole("heading", { name: "Policy versions" })).toBeVisible();
  if (!(await admin.getByText("ACTIVE", { exact: true }).isVisible())) {
    await admin.getByRole("button", { name: "Create draft version" }).click();
    await admin.getByRole("button", { name: "activate" }).first().click();
    await expect(admin.getByText("ACTIVE", { exact: true }).first()).toBeVisible();
  }

  // --- employee: upload, complete, check, submit --------------------------------------------
  const employee = await signIn(browser, "Employee");
  await employee.getByLabel(/Choose a photo or PDF/).setInputFiles({
    name: "receipt.png",
    mimeType: "image/png",
    buffer: receiptPng(),
  });
  // The worker reads the receipt; the page moves to the new draft.
  await expect(employee.getByRole("heading", { name: "Expense" })).toBeVisible({ timeout: 60_000 });
  await expect(employee.getByLabel("Merchant")).not.toHaveValue("");
  await expect(employee.getByRole("img", { name: "Receipt" })).toBeVisible();

  await employee.getByLabel("Category").selectOption({ label: "Meals" });
  await employee.getByLabel("Business purpose").fill("Client lunch (e2e)");
  await employee.getByRole("button", { name: "Save" }).click();
  // Confirm whatever the model read, so no extraction warning keeps the draft incomplete.
  for (let i = 0; i < 3; i += 1) {
    const confirm = employee.getByRole("button", { name: "confirm" }).first();
    if (!(await confirm.isVisible())) break;
    await confirm.click();
    await employee.waitForTimeout(300);
  }
  await expect(employee.getByText("READY", { exact: true })).toBeVisible();

  await employee.getByRole("button", { name: "Check policy" }).click();
  await expect(employee.getByRole("heading", { name: "Policy check" })).toBeVisible();

  await employee.getByRole("button", { name: "Submit for approval" }).click();
  await expect(employee).toHaveURL(/\/claims\//);
  await expect(employee.getByText("PENDING APPROVAL").first()).toBeVisible();
  const claimUrl = employee.url();

  // --- approver: inbox, evidence, approve ---------------------------------------------------
  const approver = await signIn(browser, "Approver");
  await expect(approver.getByRole("heading", { name: "Waiting for my approval" })).toBeVisible();
  await approver.goto(claimUrl);
  await expect(approver.getByRole("heading", { name: /Your decision/ })).toBeVisible();
  await expect(approver.getByRole("img", { name: "Receipt" })).toBeVisible();
  await expect(approver.getByRole("heading", { name: "Checks" })).toBeVisible();
  await approver.getByLabel("Comment or question").fill("Fine, client lunch.");
  await approver.getByRole("button", { name: "Approve", exact: true }).click();
  await expect(approver.getByText(/approve: Fine, client lunch\./)).toBeVisible();
  await expect(approver.getByRole("heading", { name: /Your decision/ })).toHaveCount(0);

  // --- finance: its own step if policy asked for one, then the export (mock adapter) -------
  // The mock receipt is dated months ago, so the sample policy's age rule fails and the claim
  // also needs finance: the two-step path.
  const finance = await signIn(browser, "Finance");
  await finance.goto(claimUrl);
  await expect(finance.getByRole("heading", { name: "History" })).toBeVisible();
  if (await finance.getByRole("heading", { name: /Your decision \(finance step\)/ }).isVisible()) {
    await finance.getByLabel("Comment or question").fill("Old receipt accepted: late submission approved.");
    await finance.getByRole("button", { name: "Approve", exact: true }).click();
    await expect(finance.getByRole("heading", { name: /Your decision/ })).toHaveCount(0);
  }
  await expect(async () => {
    await finance.reload();
    await expect(finance.getByText("EXPORTED", { exact: true }).first()).toBeVisible({ timeout: 2_000 });
  }).toPass({ timeout: 60_000 });
  await expect(finance.getByText(/^MOCK-/)).toBeVisible();
});
