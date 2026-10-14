import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, ApiError, patch, post } from "../api/client";
import type { Assessment, Category, Claim, Draft, Extraction } from "../api/types";
import { AssessmentPanel } from "../components/AssessmentPanel";
import { Badge, compareToReceipt, ErrorBox, Section, useLoad } from "../components/common";
import { ReceiptViewer } from "../components/ReceiptViewer";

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
  const locked = current.claim_status !== null && current.claim_status !== "NEEDS_INFO";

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

  const submit = () =>
    void run(async () => {
      const claim = await post<Claim>(`/expense-drafts/${draftId}/submit`);
      navigate(`/claims/${claim.claim_id}`);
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
                claim <Badge value={current.claim_status} />
              </Link>
            )}
          </p>
          {locked && <p className="muted">Submitted: changes wait until an approver asks for more information.</p>}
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
                <button type="button" onClick={submit} disabled={current.status !== "READY"}>
                  {current.claim_status === "NEEDS_INFO" ? "Resubmit" : "Submit for approval"}
                </button>
              </div>
            </fieldset>
          </form>
          <ErrorBox error={error} />
          {error instanceof ApiError && error.code === "APPROVER_NOT_CONFIGURED" && (
            <p className="muted">An administrator needs to assign your approver first.</p>
          )}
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
