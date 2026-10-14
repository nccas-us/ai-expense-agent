import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, setToken } from "../api/client";
import type { Claim, Draft } from "../api/types";
import { SessionProvider } from "../auth";
import { canAct, ClaimPage } from "../pages/ClaimPage";
import { changes, DraftPage } from "../pages/DraftPage";
import { validationText } from "../pages/PolicySetsPage";
import { json, mockApi } from "./fetch";

const ME = "11111111-1111-4111-8111-111111111111";
const APPROVER = "44444444-4444-4444-8444-444444444444";

const DRAFT: Draft = {
  draft_id: "d1",
  receipt_id: "r1",
  employee_user_id: ME,
  status: "NEEDS_INFO",
  version: 1,
  merchant: "Acme Bistro",
  transaction_date: "2026-10-10",
  amount: { amount: "48.27", currency: "USD" },
  category_id: null,
  category_source: null,
  business_purpose: null,
  project_code: null,
  client_name: null,
  field_sources: { merchant: "EXTRACTION", transaction_date: "EMPLOYEE", amount: "EXTRACTION" },
  issues: [{ code: "MISSING_REQUIRED_FIELD", field: "business_purpose", details: {} }],
  category_recommendation: null,
  claim_id: null,
  claim_status: null,
  created_at: "2026-10-13T00:00:00Z",
};

const CLAIM: Claim = {
  claim_id: "c1",
  draft_id: "d1",
  receipt_id: "r1",
  employee_user_id: ME,
  status: "PENDING_APPROVAL",
  submission_number: 1,
  merchant: "Acme Bistro",
  transaction_date: "2026-10-10",
  amount: { amount: "48.27", currency: "USD" },
  category_id: "cat",
  business_purpose: "Client lunch",
  project_code: null,
  client_name: null,
  approval_plan: ["MANAGER"],
  assessment: { decision: "AUTO_PROCESS", reason_codes: [] },
  approvals: [
    {
      approval_request_id: "a1",
      submission_number: 1,
      sequence: 1,
      level: "MANAGER",
      approver_user_id: APPROVER,
      approver_role: null,
      status: "PENDING",
      created_at: "2026-10-13T00:00:00Z",
      actions: [],
    },
  ],
  export: null,
  submitted_at: "2026-10-13T00:00:00Z",
  decided_at: null,
};

const ASSESSMENT = {
  assessment_id: "s1",
  draft_version: 2,
  stale: false,
  decision: "REVIEW",
  reason_codes: ["POLICY_WARN"],
  required_approvals: [],
  policy: {
    name: "Default",
    version: 1,
    status: "WARN",
    results: [
      {
        rule_id: "x",
        rule_code: "meal-max",
        rule_type: "CATEGORY_AMOUNT_LIMIT",
        result: "WARN",
        reason_code: "OVER_LIMIT",
        message: "48.27 USD is over the MEALS limit of 40.00 USD.",
        approval_level: null,
      },
    ],
  },
  duplicates: [{ candidate_draft_id: null, strength: "MEDIUM", signals: ["SAME_MERCHANT", "SAME_AMOUNT"], day_difference: 1 }],
  created_at: "2026-10-13T00:00:00Z",
};

function renderAt(path: string, route: string, element: React.ReactNode) {
  return render(
    <SessionProvider>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={route} element={element} />
          <Route path="/claims/:claimId" element={<p>claim page</p>} />
        </Routes>
      </MemoryRouter>
    </SessionProvider>,
  );
}

beforeEach(() => {
  setToken("dev-token");
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
});

describe("draft page", () => {
  it("only sends what changed and clears emptied fields", () => {
    const form = {
      merchant: "Acme Bistro",
      transaction_date: "2026-10-10",
      amount: "48.27",
      currency: "USD",
      category_id: "cat",
      business_purpose: " Client lunch ",
      project_code: "",
      client_name: "",
    };
    expect(changes(DRAFT, form)).toEqual({ category_id: "cat", business_purpose: "Client lunch" });
    expect(changes(DRAFT, { ...form, amount: "50", currency: "eur" })).toMatchObject({
      amount: { amount: "50", currency: "EUR" },
    });
    expect(changes(DRAFT, { ...form, merchant: "" })).toMatchObject({ merchant: null });
  });

  it("shows where each value came from and the extraction's confidence", async () => {
    mockApi({
      "GET /me": { user_id: ME, organization_id: "o", roles: ["EMPLOYEE"] },
      "GET /expense-drafts/d1": DRAFT,
      "GET /expense-categories": [],
      "GET /receipts/r1/extraction": { confidence: { merchant: 0.62, total: 0.99 } },
      "GET /expense-drafts/d1/assessment": () => json({ error: { code: "ASSESSMENT_NOT_AVAILABLE" } }, 404),
      "GET /receipts/r1/content": () => new Response(new Blob(["x"], { type: "image/png" })),
    });
    renderAt("/drafts/d1", "/drafts/:draftId", <DraftPage />);

    const merchant = await screen.findByText(/read from receipt \(62% sure\)/);
    expect(merchant).toBeInTheDocument();
    // The date is the employee's, and differs from... nothing read (no extraction date): changed.
    expect(screen.getByText("changed by you")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Submit for approval" })).toBeDisabled();
    expect(screen.getByText("MISSING REQUIRED FIELD")).toBeInTheDocument();
    // Inputs keep their labels (the confirm buttons sit outside them).
    expect(screen.getByLabelText("Merchant")).toHaveValue("Acme Bistro");
  });

  it("confirming an extracted value sends it unchanged", async () => {
    const calls = mockApi({
      "GET /me": { user_id: ME, organization_id: "o", roles: ["EMPLOYEE"] },
      "GET /expense-drafts/d1": DRAFT,
      "PATCH /expense-drafts/d1": { ...DRAFT, field_sources: { ...DRAFT.field_sources, merchant: "EMPLOYEE" } },
      "GET /expense-categories": [],
      "GET /receipts/r1/extraction": { confidence: {} },
      "GET /expense-drafts/d1/assessment": () => json({}, 404),
      "GET /receipts/r1/content": () => new Response(new Blob(["x"], { type: "image/png" })),
    });
    renderAt("/drafts/d1", "/drafts/:draftId", <DraftPage />);

    const [confirm] = await screen.findAllByRole("button", { name: "confirm" });
    await userEvent.click(confirm!);

    const patchCall = calls.find((c) => c.method === "PATCH");
    expect(JSON.parse(String(patchCall?.init.body))).toEqual({ merchant: "Acme Bistro" });
  });

  it("is read-only once submitted", async () => {
    mockApi({
      "GET /me": { user_id: ME, organization_id: "o", roles: ["EMPLOYEE"] },
      "GET /expense-drafts/d1": { ...DRAFT, claim_id: "c1", claim_status: "PENDING_APPROVAL" },
      "GET /expense-categories": [],
      "GET /receipts/r1/extraction": { confidence: {} },
      "GET /expense-drafts/d1/assessment": () => json({}, 404),
      "GET /receipts/r1/content": () => new Response(new Blob(["x"], { type: "image/png" })),
    });
    renderAt("/drafts/d1", "/drafts/:draftId", <DraftPage />);
    expect(await screen.findByText(/changes wait until an approver asks/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "confirm" })).not.toBeInTheDocument();
  });
});

describe("claim page", () => {
  it("offers actions only to whoever the step is assigned to", () => {
    const step = CLAIM.approvals![0];
    expect(canAct(step, CLAIM, { user_id: APPROVER, roles: ["APPROVER"] })).toBe(true);
    expect(canAct(step, CLAIM, { user_id: APPROVER, roles: ["EMPLOYEE"] })).toBe(false);
    expect(canAct(step, CLAIM, { user_id: "other", roles: ["APPROVER", "ADMIN"] })).toBe(false);
    const pool = { ...step!, approver_user_id: null, approver_role: "FINANCE" };
    expect(canAct(pool, CLAIM, { user_id: "f", roles: ["FINANCE"] })).toBe(true);
    // Never on one's own claim.
    expect(canAct(pool, CLAIM, { user_id: ME, roles: ["FINANCE"] })).toBe(false);
  });

  it("shows the evidence and records a decision", async () => {
    const calls = mockApi({
      "GET /me": { user_id: APPROVER, organization_id: "o", roles: ["APPROVER"] },
      "GET /claims/c1": CLAIM,
      "GET /claims/c1/assessment": ASSESSMENT,
      "GET /expense-drafts/d1": DRAFT,
      "GET /receipts/r1/extraction": { merchant: "Acme Bistro", transaction_date: "2026-10-09", total: { amount: "48.27", currency: "USD" }, confidence: { total: 0.99 } },
      "GET /receipts/r1/content": () => new Response(new Blob(["x"], { type: "image/png" })),
      "POST /approval-requests/a1/approve": {
        ...CLAIM,
        status: "APPROVED",
        approvals: [{ ...CLAIM.approvals![0], status: "APPROVED", actions: [{ action: "APPROVE", actor_user_id: APPROVER, reason_code: null, comment: "Fine", created_at: "t" }] }],
      },
    });
    renderAt("/claims/c1", "/claims/:claimId", <ClaimPage />);

    expect(await screen.findByText("48.27 USD is over the MEALS limit of 40.00 USD.")).toBeInTheDocument();
    expect(screen.getByText("another employee's")).toBeInTheDocument();
    // The date was set by the employee, not read from the receipt.
    await screen.findByText("changed by employee");
    const dateRow = screen.getByText("Date").closest("tr")!;
    expect(dateRow).toHaveClass("edited");
    expect(within(dateRow).getByText("2026-10-09")).toBeInTheDocument();

    await userEvent.type(screen.getByLabelText("Comment or question"), "Fine");
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));

    expect(await screen.findByText(/: Fine/)).toBeInTheDocument();
    const approve = calls.find((c) => c.path === "/approval-requests/a1/approve");
    expect(JSON.parse(String(approve?.init.body))).toEqual({ comment: "Fine" });
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  });

  it("hides actions from the employee", async () => {
    mockApi({
      "GET /me": { user_id: ME, organization_id: "o", roles: ["EMPLOYEE"] },
      "GET /claims/c1": CLAIM,
      "GET /claims/c1/assessment": ASSESSMENT,
      "GET /expense-drafts/d1": DRAFT,
      "GET /receipts/r1/extraction": { confidence: {} },
      "GET /receipts/r1/content": () => new Response(new Blob(["x"], { type: "image/png" })),
    });
    renderAt("/claims/c1", "/claims/:claimId", <ClaimPage />);
    expect(await screen.findByText("open draft")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  });
});

describe("employee edits", () => {
  it("are highlighted only when they differ from the receipt", async () => {
    const { compareToReceipt } = await import("../components/common");
    const read = { merchant: "Acme", transaction_date: "2026-10-10", total: { amount: "48.27", currency: "USD" } };
    const same = { merchant: "Acme", transaction_date: "2026-10-10", amount: { amount: "48.270", currency: "USD" } };
    expect(compareToReceipt("merchant", same, read)).toBe("same");
    expect(compareToReceipt("amount", same, read)).toBe("same");
    expect(compareToReceipt("amount", { ...same, amount: { amount: "48.27", currency: "EUR" } }, read)).toBe("changed");
    expect(compareToReceipt("transaction_date", { ...same, transaction_date: "2026-10-09" }, read)).toBe("changed");
    expect(compareToReceipt("merchant", same, null)).toBe("unknown");
  });
});

describe("policy editor", () => {
  it("turns server validation errors into readable lines", () => {
    const error = new ApiError(422, "VALIDATION_ERROR", "Request validation failed.", {
      errors: [{ loc: ["body", "rules", 0, "limits"], msg: "Value error, amounts are strings" }],
    });
    expect(validationText(error)).toBe("rules.0.limits: Value error, amounts are strings");
    expect(validationText(new ApiError(404, "NOT_FOUND", "x"))).toBeNull();
  });
});
