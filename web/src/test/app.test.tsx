import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { ApiError, api, getToken, setToken } from "../api/client";
import { App, home } from "../App";
import { SessionProvider } from "../auth";
import { apiError, mockApi } from "./fetch";

const EMPLOYEE = { user_id: "11111111-1111-4111-8111-111111111111", organization_id: "o", roles: ["EMPLOYEE"] };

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
  it("signs in with a token and shows the role's navigation", async () => {
    mockApi({ "GET /me": EMPLOYEE, "GET /expense-drafts": [] });
    renderApp();

    await userEvent.type(screen.getByLabelText("Token"), "dev-employee-token");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByText("My expenses", { selector: "a" })).toBeInTheDocument();
    expect(screen.queryByText("Approvals")).not.toBeInTheDocument();
    expect(screen.queryByText("Categories")).not.toBeInTheDocument();
    expect(getToken()).toBe("dev-employee-token");
  });

  it("rejects an unknown token and keeps nothing", async () => {
    mockApi({ "GET /me": () => apiError(401, "AUTHENTICATION_REQUIRED", "Valid bearer token required.") });
    renderApp();

    await userEvent.type(screen.getByLabelText("Token"), "nope");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("AUTHENTICATION_REQUIRED");
    expect(getToken()).toBeNull();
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
