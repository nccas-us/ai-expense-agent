import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The UI talks to the API on the same origin: in development Vite proxies /api to uvicorn, so
// no CORS configuration exists (ADR-018). In production a reverse proxy serves dist/ and /api.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    // e2e/ holds Playwright specs, run with `npm run e2e` against a live stack.
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
