import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, setToken } from "../api/client";
import type { Claim, ClaimItem, Draft } from "../api/types";
import { SessionProvider } from "../auth";
import { canAct, ClaimPage, submitBlocker } from "../pages/ClaimPage";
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

const ITEM: ClaimItem = {
  draft_id: "d1",
  receipt_id: "r1",
  position: 0,
  merchant: "Acme Bistro",
  transaction_date: "2026-10-10",
  amount: { amount: "48.27", currency: "USD" },
  category_id: "cat",
  business_purpose: "Client lunch",
  project_code: null,
  client_name: null,
  draft_status: "READY",
  decision: "REVIEW",
  reason_codes: ["POLICY_WARN"],
  assessment_id: "s1",
};

const CLAIM: Claim = {
  claim_id: "c1",
  employee_user_id: ME,
  title: "Client visit",
  status: "PENDING_APPROVAL",
  submission_number: 1,
  reimbursement: {
    method: "ZELLE",
    zelle_account: null,
    check_payable_to: null,
    check_address: null,
    details_visible: false,
  },
  total: { amount: "48.27", currency: "USD" },
  item_count: 1,
  decision: "REVIEW",
  approval_plan: ["MANAGER"],
  items: [ITEM],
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
  created_at: "2026-10-13T00:00:00Z",
};

const DRAFT_REPORT: Claim = {
  ...CLAIM,
  status: "DRAFT",
  submission_number: 0,
  reimbursement: { method: null, zelle_account: null, check_payable_to: null, check_address: null, details_visible: true },
  decision: null,
  approval_plan: [],
  items: [{ ...ITEM, decision: null, reason_codes: [], assessment_id: null }],
  approvals: [],
  submitted_at: null,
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
      "GET /claims": [DRAFT_REPORT, { ...CLAIM, claim_id: "c2", title: "Submitted already" }],
      "GET /receipts/r1/extraction": { confidence: { merchant: 0.62, total: 0.99 } },
      "GET /expense-drafts/d1/assessment": () => json({ error: { code: "ASSESSMENT_NOT_AVAILABLE" } }, 404),
      "GET /receipts/r1/content": () => new Response(new Blob(["x"], { type: "image/png" })),
    });
    renderAt("/drafts/d1", "/drafts/:draftId", <DraftPage />);

    const merchant = await screen.findByText(/read from receipt \(62% sure\)/);
    expect(merchant).toBeInTheDocument();
    // The date is the employee's, and differs from... nothing read (no extraction date): changed.
    expect(screen.getByText("changed by you")).toBeInTheDocument();
    // Expenses go to approval inside a report: offer the open one and a new one, never a
    // report that was already submitted.
    expect(screen.getByRole("button", { name: "Add to “Client visit”" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add to a new report" })).toBeInTheDocument();
    expect(screen.queryByText(/Submitted already/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Submit/ })).not.toBeInTheDocument();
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
      "GET /claims": [],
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
      "GET /claims": [CLAIM],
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
      "GET /claims/c1/items/d1/assessment": ASSESSMENT,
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
    const dateRow = screen.getByText("Date", { selector: "td" }).closest("tr")!;
    expect(dateRow).toHaveClass("edited");
    expect(within(dateRow).getByText("2026-10-09")).toBeInTheDocument();

    await userEvent.type(screen.getByLabelText("Comment or question"), "Fine");
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));

    // The approver sees how the employee is paid, not the account itself.
    expect(screen.getByText("Zelle")).toBeInTheDocument();
    expect(await screen.findByText(/: Fine/)).toBeInTheDocument();
    const approve = calls.find((c) => c.path === "/approval-requests/a1/approve");
    expect(JSON.parse(String(approve?.init.body))).toEqual({ comment: "Fine" });
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  });

  it("hides actions from the employee", async () => {
    mockApi({
      "GET /me": { user_id: ME, organization_id: "o", roles: ["EMPLOYEE"] },
      "GET /claims/c1": CLAIM,
      "GET /claims/c1/items/d1/assessment": ASSESSMENT,
      "GET /expense-drafts/d1": DRAFT,
      "GET /receipts/r1/extraction": { confidence: {} },
      "GET /receipts/r1/content": () => new Response(new Blob(["x"], { type: "image/png" })),
    });
    renderAt("/claims/c1", "/claims/:claimId", <ClaimPage />);
    expect(await screen.findByText("Client visit")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Submit report/ })).not.toBeInTheDocument();
  });

  it("lets the employee assemble and submit a report", async () => {
    const ready: Claim = {
      ...DRAFT_REPORT,
      reimbursement: { method: "ZELLE", zelle_account: "alex@example.com", check_payable_to: null, check_address: null, details_visible: true },
    };
    const calls = mockApi({
      "GET /me": { user_id: ME, organization_id: "o", roles: ["EMPLOYEE"] },
      "GET /claims/c1": DRAFT_REPORT,
      "GET /expense-drafts": [],
      "PATCH /claims/c1": ready,
      "POST /claims/c1/submit": { ...CLAIM },
    });
    renderAt("/claims/c1", "/claims/:claimId", <ClaimPage />);

    const submit = await screen.findByRole("button", { name: "Submit report for approval" });
    expect(submit).toBeDisabled();
    expect(screen.getByText("Choose how you want to be reimbursed.")).toBeInTheDocument();

    await userEvent.click(screen.getByLabelText("Zelle"));
    await userEvent.type(screen.getByLabelText("Zelle email or US mobile number"), "alex@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Save payment details" }));

    expect(await screen.findByText("Zelle to alex@example.com")).toBeInTheDocument();
    const saved = calls.find((c) => c.method === "PATCH");
    expect(JSON.parse(String(saved?.init.body))).toEqual({
      reimbursement: { method: "ZELLE", zelle_account: "alex@example.com" },
    });
    await userEvent.click(screen.getByRole("button", { name: "Submit report for approval" }));
    expect(calls.some((c) => c.method === "POST" && c.path === "/claims/c1/submit")).toBe(true);
    expect(await screen.findByText("PENDING APPROVAL")).toBeInTheDocument();
  });

  it("asks for a payee and a mailing address for checks", async () => {
    const calls = mockApi({
      "GET /me": { user_id: ME, organization_id: "o", roles: ["EMPLOYEE"] },
      "GET /claims/c1": DRAFT_REPORT,
      "GET /expense-drafts": [],
      "PATCH /claims/c1": DRAFT_REPORT,
    });
    renderAt("/claims/c1", "/claims/:claimId", <ClaimPage />);
    await userEvent.click(await screen.findByLabelText("Check by mail"));
    await userEvent.type(screen.getByLabelText("Make the check payable to"), "Alex Example");
    await userEvent.type(screen.getByLabelText("Mailing address"), "1 Main St");
    await userEvent.type(screen.getByLabelText("City"), "Springfield");
    await userEvent.type(screen.getByLabelText("State"), "il");
    await userEvent.type(screen.getByLabelText("ZIP"), "62701");
    await userEvent.click(screen.getByRole("button", { name: "Save payment details" }));
    const saved = calls.find((c) => c.method === "PATCH");
    expect(JSON.parse(String(saved?.init.body))).toEqual({
      reimbursement: {
        method: "CHECK",
        check_payable_to: "Alex Example",
        mailing_address: { line1: "1 Main St", line2: null, city: "Springfield", state: "IL", postal_code: "62701" },
      },
    });
  });

  it("explains what blocks submission", () => {
    const zelle = { ...DRAFT_REPORT.reimbursement, method: "ZELLE" as const };
    expect(submitBlocker({ ...DRAFT_REPORT, items: [] })).toBe("Add at least one expense.");
    expect(
      submitBlocker({ ...DRAFT_REPORT, reimbursement: zelle, items: [{ ...ITEM, draft_status: "NEEDS_INFO" }] }),
    ).toBe("Complete every expense first.");
    expect(submitBlocker(DRAFT_REPORT)).toBe("Choose how you want to be reimbursed.");
    expect(
      submitBlocker({
        ...DRAFT_REPORT,
        reimbursement: zelle,
        items: [ITEM, { ...ITEM, draft_id: "d2", amount: { amount: "5", currency: "EUR" } }],
      }),
    ).toBe("All expenses in a report must use one currency.");
    expect(submitBlocker({ ...DRAFT_REPORT, reimbursement: zelle })).toBeNull();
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
