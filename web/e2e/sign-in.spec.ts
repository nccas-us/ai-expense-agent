import { expect, test, type BrowserContextOptions } from "@playwright/test";

// Invitation -> password -> session cookie -> sign out -> sign in, in a real browser
// (ADR-020). Each run invites a fresh email into the development database.
test("an invited user sets a password and signs in with it", async ({ browser }, testInfo) => {
  const options = testInfo.project.use as BrowserContextOptions;
  const email = `e2e-${Date.now()}-${testInfo.project.name}@example.test`;
  const password = "four random words e2e";

  // --- admin (development token) invites --------------------------------------------------
  const admin = await (await browser.newContext(options)).newPage();
  await admin.goto("/");
  await admin.getByText("Development sign-in").click();
  await admin.getByRole("button", { name: "Admin", exact: true }).click();
  await admin.getByRole("link", { name: "Users" }).click();
  await admin.getByLabel("Email").fill(email);
  await admin.getByLabel("Name").fill("Erin Example");
  await admin.getByRole("button", { name: "Invite" }).click();
  const link = await admin.getByLabel("Invitation link").inputValue();
  expect(link).toContain("/invite#");
  await expect(admin.getByText(email).first()).toBeVisible();

  // --- the invited person, in their own browser --------------------------------------------
  const context = await browser.newContext(options);
  const page = await context.newPage();
  await page.goto(new URL(link).pathname + new URL(link).hash);
  await expect(page.getByRole("heading", { name: "Welcome" })).toBeVisible();
  await expect(page.getByText(email)).toBeVisible();
  expect(new URL(page.url()).hash).toBe(""); // token cleared from the address bar
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByLabel("Confirm password").fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "My expense reports" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Erin Example" })).toBeVisible();

  // The session is an HttpOnly cookie the page can't read.
  const cookies = await context.cookies();
  const session = cookies.find((c) => c.name.endsWith("expense_session"));
  expect(session?.httpOnly).toBe(true);
  expect(session?.sameSite).toBe("Lax");
  expect(await page.evaluate(() => document.cookie)).not.toContain("expense_session");

  // A reload keeps the session; signing out ends it.
  await page.reload();
  await expect(page.getByRole("link", { name: "Erin Example" })).toBeVisible();
  await page.getByRole("button", { name: "sign out" }).click();
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();

  // Wrong password, then the right one.
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill("not my password at all");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toContainText("INVALID_CREDENTIALS");
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "My expense reports" })).toBeVisible();

  // The account page shows the password method.
  await page.getByRole("link", { name: "Erin Example" }).click();
  await expect(page.getByText("Password: set")).toBeVisible();

  // --- the admin disables the account: the next request is refused --------------------------
  await admin.reload();
  await admin.locator("tr", { hasText: email }).getByRole("button", { name: "Disable" }).click();
  await expect(admin.locator("tr", { hasText: email }).getByText("DISABLED")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
});
