import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, patch, post } from "../api/client";
import type { Assessment, Category, Claim, Draft, Extraction } from "../api/types";
import { AssessmentPanel } from "../components/AssessmentPanel";
import { Badge, compareToReceipt, ErrorBox, Section, useLoad } from "../components/common";
import { ReceiptViewer } from "../components/ReceiptViewer";
import { newReportTitle } from "./ExpensesPage";

interface Form {
  merchant: string;
  transaction_date: string;
  amount: string;
  currency: string;
  category_id: string;
  business_purpose: string;
  project_code: string;
  client_name: string;
}

function toForm(draft: Draft): Form {
  return {
    merchant: draft.merchant ?? "",
    transaction_date: draft.transaction_date ?? "",
    amount: draft.amount?.amount ?? "",
    currency: draft.amount?.currency ?? "USD",
    category_id: draft.category_id ?? "",
    business_purpose: draft.business_purpose ?? "",
    project_code: draft.project_code ?? "",
    client_name: draft.client_name ?? "",
  };
}

const EXTRACTION_FIELD: Record<string, string> = {
  merchant: "merchant",
  transaction_date: "transaction_date",
  amount: "total",
};

/** Only what changed; empty text clears the field (null). */
export function changes(draft: Draft, form: Form): Record<string, unknown> {
  const before = toForm(draft);
  const body: Record<string, unknown> = {};
  for (const key of ["merchant", "transaction_date", "category_id", "business_purpose", "project_code", "client_name"] as const) {
    if (form[key] !== before[key]) body[key] = form[key].trim() || null;
  }
  if (form.amount !== before.amount || form.currency !== before.currency) {
    body.amount = form.amount.trim()
      ? { amount: form.amount.trim(), currency: form.currency.trim().toUpperCase() }
      : null;
  }
  return body;
}

export function DraftPage() {
  const { draftId = "" } = useParams();
  const navigate = useNavigate();
  const draft = useLoad(() => api<Draft>(`/expense-drafts/${draftId}`), [draftId]);
  const categories = useLoad(() => api<Category[]>("/expense-categories"), []);
  const reports = useLoad(() => api<Claim[]>("/claims"), []);
  const openReports = (reports.data ?? []).filter((r) => r.status === "DRAFT" || r.status === "NEEDS_INFO");
  const [extraction, setExtraction] = useState<Extraction | null>(null);
  const [assessment, setAssessment] = useState<Assessment | null>(null);
  const [form, setForm] = useState<Form | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!draft.data) return;
    setForm(toForm(draft.data));
    api<Extraction>(`/receipts/${draft.data.receipt_id}/extraction`).then(setExtraction, () => setExtraction(null));
    api<Assessment>(`/expense-drafts/${draftId}/assessment`).then(setAssessment, () => setAssessment(null));
  }, [draft.data, draftId]);

  if (draft.error) return <ErrorBox error={draft.error} />;
  if (!draft.data || !form) return <p className="muted">Loading…</p>;
  const current = draft.data;
  const locked =
    current.claim_status !== null && current.claim_status !== "DRAFT" && current.claim_status !== "NEEDS_INFO";

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  function save(event: { preventDefault(): void }) {
    event.preventDefault();
    if (!form) return;
    const body = changes(current, form);
    if (Object.keys(body).length === 0) return;
    void run(async () => draft.setData(await patch<Draft>(`/expense-drafts/${draftId}`, body)));
  }

  function confirm(field: "merchant" | "transaction_date" | "amount") {
    // Sending the unchanged value marks it as checked by the employee (API_SPEC §6).
    const body = field === "amount" ? { amount: current.amount } : { [field]: current[field] };
    void run(async () => draft.setData(await patch<Draft>(`/expense-drafts/${draftId}`, body)));
  }

  const check = () => void run(async () => setAssessment(await post<Assessment>(`/expense-drafts/${draftId}/assessments`)));

  // Expenses are submitted as part of an expense report (ADR-019).
  const addTo = (claimId: string) =>
    void run(async () => {
      await post<Claim>(`/claims/${claimId}/items`, { draft_id: draftId });
      navigate(`/claims/${claimId}`);
    });

  const newReport = () =>
    void run(async () => {
      const report = await post<Claim>("/claims", { title: newReportTitle() });
      await post<Claim>(`/claims/${report.claim_id}/items`, { draft_id: draftId });
      navigate(`/claims/${report.claim_id}`);
    });

  function source(field: "merchant" | "transaction_date" | "amount") {
    const origin = current.field_sources[field];
    const confidence = extraction?.confidence[EXTRACTION_FIELD[field] ?? field];
    if (origin === "EMPLOYEE") {
      return compareToReceipt(field, current, extraction) === "same" ? (
        <span className="source">confirmed by you</span>
      ) : (
        <span className="source employee">changed by you</span>
      );
    }
    return (
      <span className="source extraction">
        read from receipt{confidence !== undefined && ` (${Math.round(confidence * 100)}% sure)`}
        {!locked && (
          <button type="button" className="link" onClick={() => confirm(field)} disabled={busy}>
            confirm
          </button>
        )}
      </span>
    );
  }

  const set = (key: keyof Form) => (event: { target: { value: string } }) =>
    setForm({ ...form, [key]: event.target.value });
  const active = (categories.data ?? []).filter((c) => c.active || c.category_id === current.category_id);

  return (
    <div className="split">
      <div>
        <Section title="Expense">
          <p>
            Status <Badge value={current.status} />{" "}
            {current.claim_id && (
              <Link to={`/claims/${current.claim_id}`}>
                in report <Badge value={current.claim_status} />
              </Link>
            )}
          </p>
          {locked && (
            <p className="muted">Its report was submitted: changes wait until an approver asks for more information.</p>
          )}
          {current.issues.length > 0 && (
            <ul className="issues">
              {current.issues.map((issue, i) => (
                <li key={i}>
                  <Badge value={issue.code} /> {issue.field?.replaceAll("_", " ")}
                </li>
              ))}
            </ul>
          )}
          <form onSubmit={save} className="fields">
            <fieldset disabled={locked || busy}>
              {/* The source note sits outside each <label>: a button inside a label would
                  take over the label's association and leave the input unnamed. */}
              <div className="field">
                <label>
                  Merchant
                  <input value={form.merchant} onChange={set("merchant")} maxLength={200} />
                </label>
                {source("merchant")}
              </div>
              <div className="field">
                <label>
                  Date
                  <input type="date" value={form.transaction_date} onChange={set("transaction_date")} />
                </label>
                {source("transaction_date")}
              </div>
              <div className="field">
                <span className="row">
                  <label className="grow">
                    Amount
                    <input value={form.amount} onChange={set("amount")} inputMode="decimal" placeholder="48.27" />
                  </label>
                  <label>
                    Currency
                    <input value={form.currency} onChange={set("currency")} maxLength={3} className="currency" />
                  </label>
                </span>
                {source("amount")}
              </div>
              <label>
                Category
                <select value={form.category_id} onChange={set("category_id")}>
                  <option value="">— choose —</option>
                  {active.map((c) => (
                    <option key={c.category_id} value={c.category_id}>
                      {c.name}
                    </option>
                  ))}
                </select>
              </label>
              {current.category_source && (
                <p className="source">set by {current.category_source.replaceAll("_", " ").toLowerCase()}</p>
              )}
              {current.category_recommendation &&
                !current.category_recommendation.applied &&
                current.category_recommendation.category_id &&
                current.category_recommendation.category_id !== current.category_id && (
                <p className="muted">
                  Suggested: {categories.data?.find((c) => c.category_id === current.category_recommendation?.category_id)?.name}
                  {current.category_recommendation.rationale && ` — ${current.category_recommendation.rationale}`}
                </p>
              )}
              <label>
                Business purpose
                <input value={form.business_purpose} onChange={set("business_purpose")} maxLength={500} />
              </label>
              <label>
                Project code
                <input value={form.project_code} onChange={set("project_code")} maxLength={64} />
              </label>
              <label>
                Client
                <input value={form.client_name} onChange={set("client_name")} maxLength={200} />
              </label>
              <div className="actions">
                <button type="submit">Save</button>
                <button type="button" className="secondary" onClick={check}>
                  Check policy
                </button>
              </div>
            </fieldset>
          </form>
          {current.claim_id === null && (
            <div className="add-to-report">
              <p className="muted">Submit expenses by adding them to an expense report.</p>
              <div className="actions">
                {openReports.map((report) => (
                  <button key={report.claim_id} type="button" className="secondary" onClick={() => addTo(report.claim_id)} disabled={busy}>
                    Add to “{report.title}”
                  </button>
                ))}
                <button type="button" onClick={newReport} disabled={busy}>
                  Add to a new report
                </button>
              </div>
            </div>
          )}
          {current.claim_id && !locked && (
            <p>
              <Link to={`/claims/${current.claim_id}`}>Back to the report</Link>
            </p>
          )}
          <ErrorBox error={error} />
        </Section>
        {assessment && (
          <Section title="Policy check">
            <AssessmentPanel assessment={assessment} />
          </Section>
        )}
      </div>
      <Section title="Receipt">
        <ReceiptViewer receiptId={current.receipt_id} />
      </Section>
    </div>
  );
}
