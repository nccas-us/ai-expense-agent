import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { ApiError, api, getToken, setToken } from "../api/client";
import { App, home } from "../App";
import { SessionProvider } from "../auth";
import { apiError, json, mockApi } from "./fetch";

const EMPLOYEE = {
  user_id: "11111111-1111-4111-8111-111111111111",
  organization_id: "o",
  organization_name: null,
  roles: ["EMPLOYEE"],
  email: null,
  display_name: null,
  has_password: false,
  identities: [],
  auth: "DEV_TOKEN",
};
const CONFIG = {
  password: true,
  providers: [{ name: "google", label: "Google", accepts_invitations: true }],
  dev_tokens: true,
};

function renderApp(path = "/") {
  return render(
    <SessionProvider>
      <MemoryRouter initialEntries={[path]}>
        <App />
      </MemoryRouter>
    </SessionProvider>,
  );
}

describe("api client", () => {
  it("sends the bearer token and parses the error envelope", async () => {
    setToken("dev-employee-token");
    const calls = mockApi({
      "GET /claims/x": () => apiError(404, "NOT_FOUND", "Expense claim not found."),
    });

    const error = await api("/claims/x").catch((err: unknown) => err);

    expect(new Headers(calls[0]?.init.headers).get("Authorization")).toBe("Bearer dev-employee-token");
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 404, code: "NOT_FOUND", message: "Expense claim not found." });
  });

  it("maps a non-JSON failure to a generic error", async () => {
    mockApi({ "GET /me": () => new Response("<html>", { status: 502 }) });
    await expect(api("/me")).rejects.toMatchObject({ status: 502, code: "HTTP_ERROR" });
  });
});

describe("sign-in", () => {
  it("signs in with a development token and shows the role's navigation", async () => {
    mockApi({
      // No session yet: /me answers only once the token is sent.
      "GET /me": (_url: string, init: RequestInit) =>
        new Headers(init.headers).get("Authorization")
          ? json(EMPLOYEE)
          : apiError(401, "AUTHENTICATION_REQUIRED", "Sign in required."),
      "GET /auth/config": CONFIG,
      "GET /expense-drafts": [],
    });
    renderApp();

    await userEvent.click(await screen.findByText("Development sign-in"));
    await userEvent.type(screen.getByLabelText("Token"), "dev-employee-token");
    await userEvent.click(screen.getByRole("button", { name: "Use token" }));

    expect(await screen.findByText("My expenses", { selector: "a" })).toBeInTheDocument();
    expect(screen.queryByText("Approvals")).not.toBeInTheDocument();
    expect(screen.queryByText("Categories")).not.toBeInTheDocument();
    expect(getToken()).toBe("dev-employee-token");
  });

  it("rejects an unknown token and keeps nothing", async () => {
    mockApi({
      "GET /me": () => apiError(401, "AUTHENTICATION_REQUIRED", "Sign in required."),
      "GET /auth/config": CONFIG,
    });
    renderApp();

    await userEvent.click(await screen.findByText("Development sign-in"));
    await userEvent.type(screen.getByLabelText("Token"), "nope");
    await userEvent.click(screen.getByRole("button", { name: "Use token" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("AUTHENTICATION_REQUIRED");
    expect(getToken()).toBeNull();
  });

  it("signs in with email and password through the session cookie", async () => {
    const calls = mockApi({
      "GET /me": () => apiError(401, "AUTHENTICATION_REQUIRED", "Sign in required."),
      "GET /auth/config": CONFIG,
      "POST /auth/login": { ...EMPLOYEE, auth: "SESSION", display_name: "Pat Person" },
      "GET /expense-drafts": [],
    });
    renderApp();

    await userEvent.type(await screen.findByLabelText("Email"), "pat@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "correct horse battery");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByText("Pat Person")).toBeInTheDocument();
    const login = calls.find((c) => c.path === "/auth/login");
    expect(JSON.parse(login?.init.body as string)).toEqual({ email: "pat@example.com", password: "correct horse battery" });
    const headers = new Headers(login?.init.headers);
    expect(headers.get("X-CSRF-Protection")).toBe("1");
    expect(headers.get("Authorization")).toBeNull();
    expect(getToken()).toBeNull();
  });

  it("offers configured providers and explains a failed redirect", async () => {
    mockApi({
      "GET /me": () => apiError(401, "AUTHENTICATION_REQUIRED", "Sign in required."),
      "GET /auth/config": CONFIG,
    });
    renderApp("/login?error=NO_ACCOUNT");

    const google = await screen.findByRole("link", { name: "Continue with Google" });
    expect(google).toHaveAttribute("href", "/api/v1/auth/oidc/google/start?intent=login");
    expect(screen.getByRole("alert")).toHaveTextContent("Ask an admin to invite you");
  });

  it("accepts an invitation from the link fragment", async () => {
    window.history.replaceState(null, "", "/invite#tok-123");
    const calls = mockApi({
      "GET /me": () => apiError(401, "AUTHENTICATION_REQUIRED", "Sign in required."),
      "GET /auth/config": CONFIG,
      "POST /auth/links/inspect": {
        purpose: "INVITE",
        email: "pat@example.com",
        display_name: "Pat",
        organization_name: "Acme",
        expires_at: "2026-10-20T00:00:00Z",
      },
      "POST /auth/links/complete": { ...EMPLOYEE, auth: "SESSION", display_name: "Pat" },
      "GET /expense-drafts": [],
    });
    renderApp("/invite");

    expect(await screen.findByText("Acme")).toBeInTheDocument();
    // The token left the address bar as soon as it was read.
    expect(window.location.hash).toBe("");
    await userEvent.type(screen.getByLabelText("Password"), "a long enough secret");
    await userEvent.type(screen.getByLabelText("Confirm password"), "a long enough secret");
    await userEvent.click(screen.getByRole("button", { name: "Create account" }));

    expect(await screen.findByText("My expenses", { selector: "a" })).toBeInTheDocument();
    const complete = calls.find((c) => c.path === "/auth/links/complete");
    expect(JSON.parse(complete?.init.body as string)).toEqual({ token: "tok-123", password: "a long enough secret" });
  });

  it("restores the session from sessionStorage", async () => {
    setToken("dev-admin-token");
    mockApi({
      "GET /me": { ...EMPLOYEE, roles: ["ADMIN"] },
      "GET /expense-categories": [],
    });
    renderApp("/admin/categories");
    expect(await screen.findByText("Categories", { selector: "a" })).toBeInTheDocument();
    expect(screen.queryByText("My expenses")).not.toBeInTheDocument();
  });

  it("sends each role to its first page", () => {
    expect(home(["EMPLOYEE"])).toBe("/expenses");
    expect(home(["APPROVER"])).toBe("/inbox");
    expect(home(["AUDITOR"])).toBe("/claims");
    expect(home(["ADMIN"])).toBe("/claims");
  });
});
