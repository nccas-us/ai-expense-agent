import { defineConfig, devices } from "@playwright/test";

// End-to-end check against a running stack (not started here):
//   uvicorn --factory app.main:create_app            (API, port 8000)
//   AI_PROVIDER=mock python -m app.worker            (mock extraction: no paid calls)
//   npm run dev                                      (this UI, port 5173)
// then: npm run e2e. It writes sample data into the configured (development) database.
// The flow runs twice: desktop, and a phone (Pixel 7 viewport and touch) for the mobile layout.
export default defineConfig({
  testDir: "./e2e",
  timeout: 180_000,
  fullyParallel: false,
  workers: 1,
  reporter: "list",
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://127.0.0.1:5173",
    trace: "retain-on-failure",
  },
  projects: [
    { name: "desktop", use: { viewport: { width: 1280, height: 900 } } },
    { name: "phone", use: { ...devices["Pixel 7"] } },
  ],
});
