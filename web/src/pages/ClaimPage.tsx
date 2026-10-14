import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, ApiError, patch, post, request } from "../api/client";
import type { ApprovalStep, Assessment, Claim, ClaimItem, Draft, Extraction } from "../api/types";
import { AssessmentPanel } from "../components/AssessmentPanel";
import { Badge, compareToReceipt, ErrorBox, Money, Section, shortId, useLoad } from "../components/common";
import { ReceiptUpload } from "../components/ReceiptUpload";
import { ReceiptViewer } from "../components/ReceiptViewer";
import { ReimbursementForm, ReimbursementSummary, type ReimbursementInput } from "../components/Reimbursement";
import { useSession } from "../auth";

const REJECTION_REASONS = [
  "NOT_BUSINESS_RELATED",
  "POLICY_VIOLATION",
  "DUPLICATE",
  "INSUFFICIENT_DOCUMENTATION",
  "OTHER",
] as const;

const EDITABLE = new Set(["DRAFT", "NEEDS_INFO"]);

/** Whether the UI should offer actions on this step. The API decides; this only avoids
 * showing buttons that would certainly be refused. */
export function canAct(
  step: ApprovalStep | undefined,
  claim: Claim,
  me: { user_id: string; roles: string[] } | null,
): boolean {
  if (!step || !me || claim.employee_user_id === me.user_id) return false;
  if (step.approver_user_id) return step.approver_user_id === me.user_id && me.roles.includes("APPROVER");
  return step.approver_role === "FINANCE" && me.roles.includes("FINANCE");
}

/** Why the report can't be submitted yet, or null when it can. */
export function submitBlocker(claim: Claim): string | null {
  if (claim.items.length === 0) return "Add at least one expense.";
  if (claim.items.some((item) => item.draft_status !== "READY")) return "Complete every expense first.";
  if (!claim.reimbursement.method) return "Choose how you want to be reimbursed.";
  const currencies = new Set(claim.items.map((item) => item.amount?.currency));
  if (currencies.size > 1) return "All expenses in a report must use one currency.";
  return null;
}

function Evidence({ item }: { item: ClaimItem }) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const [extraction, setExtraction] = useState<Extraction | null>(null);
  useEffect(() => {
    api<Draft>(`/expense-drafts/${item.draft_id}`).then(setDraft, () => setDraft(null));
    api<Extraction>(`/receipts/${item.receipt_id}/extraction`).then(setExtraction, () => setExtraction(null));
  }, [item.draft_id, item.receipt_id]);

  const rows: [string, string, React.ReactNode, string | null | undefined, number | undefined][] = [
    ["merchant", "Merchant", item.merchant, extraction?.merchant, extraction?.confidence.merchant],
    ["transaction_date", "Date", item.transaction_date, extraction?.transaction_date, extraction?.confidence.transaction_date],
    [
      "amount",
      "Amount",
      <Money value={item.amount} />,
      extraction?.total ? `${extraction.total.amount} ${extraction.total.currency}` : null,
      extraction?.confidence.total,
    ],
  ];
  return (
    <table className="evidence responsive">
      <thead>
        <tr>
          <th>Field</th>
          <th>Claimed</th>
          <th>Read from receipt</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(([key, label, value, extracted, confidence]) => {
          const byEmployee = draft?.field_sources[key] === "EMPLOYEE";
          const changed =
            byEmployee &&
            compareToReceipt(key as "merchant" | "transaction_date" | "amount", item, extraction) !== "same";
          return (
            <tr key={key} className={changed ? "edited" : undefined}>
              <td data-label="Field">{label}</td>
              <td data-label="Claimed">
                {value}
                {changed && <span className="source employee">changed by employee</span>}
                {byEmployee && !changed && <span className="source">confirmed by employee</span>}
              </td>
              <td data-label="Read from receipt">
                {extracted ?? <span className="muted">—</span>}
                {confidence !== undefined && <span className="muted"> ({Math.round(confidence * 100)}%)</span>}
              </td>
            </tr>
          );
        })}
        <tr>
          <td data-label="Field">Purpose</td>
          <td data-label="Claimed" colSpan={2}>
            {item.business_purpose ?? "—"}
          </td>
        </tr>
        {(item.project_code || item.client_name) && (
          <tr>
            <td data-label="Field">Project / client</td>
            <td data-label="Claimed" colSpan={2}>
              {item.project_code ?? "—"} / {item.client_name ?? "—"}
            </td>
          </tr>
        )}
        {draft?.category_source && (
          <tr>
            <td data-label="Field">Category set by</td>
            <td data-label="Claimed" colSpan={2}>
              {draft.category_source.replaceAll("_", " ").toLowerCase()}
            </td>
          </tr>
        )}
      </tbody>
    </table>
  );
}

function ItemDetail({ claim, item }: { claim: Claim; item: ClaimItem }) {
  const assessment = useLoad(
    () => api<Assessment>(`/claims/${claim.claim_id}/items/${item.draft_id}/assessment`),
    [claim.claim_id, item.draft_id, claim.submission_number],
  );
  return (
    <div className="split">
      <div>
        <Section title={item.merchant ?? "Expense"}>
          <Evidence item={item} />
        </Section>
        <Section title="Checks">
          {assessment.data ? (
            <AssessmentPanel assessment={assessment.data} />
          ) : assessment.error instanceof ApiError && assessment.error.code === "ASSESSMENT_NOT_AVAILABLE" ? (
            <p className="muted">Not checked yet: submitting the report runs the checks.</p>
          ) : (
            <ErrorBox error={assessment.error} />
          )}
        </Section>
      </div>
      <Section title="Receipt">
        <ReceiptViewer receiptId={item.receipt_id} />
      </Section>
    </div>
  );
}

function Decide({ step, onDone }: { step: ApprovalStep; onDone: (claim: Claim) => void }) {
  const [comment, setComment] = useState("");
  const [reason, setReason] = useState<string>("NOT_BUSINESS_RELATED");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const base = `/approval-requests/${step.approval_request_id}`;

  async function act(path: string, body: unknown) {
    setBusy(true);
    setError(null);
    try {
      onDone(await post<Claim>(path, body));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="decide">
      <label>
        Comment or question
        <textarea value={comment} onChange={(e) => setComment(e.target.value)} maxLength={1000} rows={3} />
      </label>
      <div className="actions">
        <button disabled={busy} onClick={() => void act(`${base}/approve`, { comment: comment.trim() || null })}>
          Approve
        </button>
        <button
          className="secondary"
          disabled={busy || !comment.trim()}
          title="Ask the employee; type the question first"
          onClick={() => void act(`${base}/request-info`, { question: comment.trim() })}
        >
          Ask for information
        </button>
        <select value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Rejection reason">
          {REJECTION_REASONS.map((r) => (
            <option key={r} value={r}>
              {r.replaceAll("_", " ").toLowerCase()}
            </option>
          ))}
        </select>
        <button
          className="danger"
          disabled={busy}
          onClick={() => void act(`${base}/reject`, { reason_code: reason, comment: comment.trim() || null })}
        >
          Reject
        </button>
      </div>
      <ErrorBox error={error} />
    </div>
  );
}

function Assemble({ claim, onChange }: { claim: Claim; onChange: (claim: Claim) => void }) {
  const navigate = useNavigate();
  const loose = useLoad(() => api<Draft[]>("/expense-drafts?limit=100"), [claim.item_count]);
  const [title, setTitle] = useState(claim.title);
  const [error, setError] = useState<unknown>(null);
  const available = (loose.data ?? []).filter((d) => d.claim_id === null);
  const base = `/claims/${claim.claim_id}`;

  async function run(action: () => Promise<Claim | void>) {
    setError(null);
    try {
      const updated = await action();
      if (updated) onChange(updated);
    } catch (err) {
      setError(err);
    }
  }

  const add = (draftId: string) => run(() => post<Claim>(`${base}/items`, { draft_id: draftId }));
  const remove = (draftId: string) =>
    run(async () => (await request(`${base}/items/${draftId}`, { method: "DELETE" })).json() as Promise<Claim>);
  const saveTitle = () => run(() => patch<Claim>(base, { title: title.trim() }));
  const saveReimbursement = (input: ReimbursementInput) => run(() => patch<Claim>(base, { reimbursement: input }));
  const submit = () => run(() => post<Claim>(`${base}/submit`));
  const remove_report = () =>
    run(async () => {
      await request(base, { method: "DELETE" });
      navigate("/expenses");
    });
  const blocker = submitBlocker(claim);
  const errorField =
    error instanceof ApiError && error.code === "VALIDATION_ERROR" ? (error.details.field as string | undefined) : null;

  return (
    <>
      <Section title="Report details">
        <div className="row wrap">
          <label className="grow">
            Report title
            <input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200} />
          </label>
          {title.trim() && title.trim() !== claim.title && (
            <button className="secondary align-end" onClick={() => void saveTitle()}>
              Save title
            </button>
          )}
        </div>
        <ReimbursementForm saved={claim.reimbursement} onSave={(input) => void saveReimbursement(input)} errorField={errorField} />
        {claim.reimbursement.method && (
          <p className="muted">
            Saved: <ReimbursementSummary value={claim.reimbursement} />
          </p>
        )}
      </Section>
      <Section title="Add expenses">
        <ReceiptUpload label="Upload a receipt into this report" onReady={(draftId) => add(draftId)} />
        {available.length > 0 && (
          <label>
            Or add an expense you already uploaded
            <select value="" onChange={(e) => e.target.value && void add(e.target.value)}>
              <option value="">— choose —</option>
              {available.map((d) => (
                <option key={d.draft_id} value={d.draft_id}>
                  {d.transaction_date ?? "?"} · {d.merchant ?? "unknown"} · {d.amount ? `${d.amount.amount} ${d.amount.currency}` : "no amount"}
                </option>
              ))}
            </select>
          </label>
        )}
      </Section>
      <div className="submit-bar">
        <button onClick={() => void submit()} disabled={blocker !== null}>
          {claim.status === "NEEDS_INFO" ? "Resubmit report" : "Submit report for approval"}
        </button>
        {blocker && <span className="muted">{blocker}</span>}
        {claim.status === "DRAFT" && (
          <button className="link" onClick={() => void remove_report()}>
            delete report
          </button>
        )}
      </div>
      <ErrorBox error={error} />
      <ItemsTable claim={claim} editable onRemove={(id) => void remove(id)} />
    </>
  );
}

function ItemsTable({
  claim,
  editable,
  selected,
  onSelect,
  onRemove,
}: {
  claim: Claim;
  editable?: boolean;
  selected?: string | null;
  onSelect?: (draftId: string) => void;
  onRemove?: (draftId: string) => void;
}) {
  if (claim.items.length === 0) {
    return (
      <Section title="Expenses">
        <p className="muted">No expenses in this report yet: upload a receipt or add one above.</p>
      </Section>
    );
  }
  return (
    <Section title={`Expenses (${claim.items.length})`}>
      <table className="responsive">
        <thead>
          <tr>
            <th>Date</th>
            <th>Merchant</th>
            <th>Amount</th>
            <th>Status</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {claim.items.map((item) => (
            <tr key={item.draft_id} className={selected === item.draft_id ? "selected" : undefined}>
              <td data-label="Date">{item.transaction_date ?? "—"}</td>
              <td data-label="Merchant">
                {editable ? (
                  <Link to={`/drafts/${item.draft_id}`}>{item.merchant ?? "(unknown merchant)"}</Link>
                ) : (
                  item.merchant
                )}
              </td>
              <td data-label="Amount">
                <Money value={item.amount} />
              </td>
              <td data-label="Status">
                {item.decision ? <Badge value={item.decision} /> : <Badge value={item.draft_status} />}
              </td>
              <td data-label="">
                {onSelect && (
                  <button className="link" onClick={() => onSelect(item.draft_id)}>
                    {selected === item.draft_id ? "showing" : "review"}
                  </button>
                )}
                {editable && onRemove && (
                  <button className="link" onClick={() => onRemove(item.draft_id)}>
                    remove
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
        {claim.total && (
          <tfoot>
            <tr>
              <td data-label="" colSpan={2}>
                <strong>Total</strong>
              </td>
              <td data-label="Total">
                <strong>
                  <Money value={claim.total} />
                </strong>
              </td>
              <td colSpan={2} />
            </tr>
          </tfoot>
        )}
      </table>
    </Section>
  );
}

export function ClaimPage() {
  const { claimId = "" } = useParams();
  const { me, has } = useSession();
  const claim = useLoad(() => api<Claim>(`/claims/${claimId}`), [claimId]);
  const [selected, setSelected] = useState<string | null>(null);
  const [exportError, setExportError] = useState<unknown>(null);

  if (claim.error) return <ErrorBox error={claim.error} />;
  if (!claim.data) return <p className="muted">Loading…</p>;
  const current = claim.data;
  const mine = current.employee_user_id === me?.user_id;
  const assembling = mine && EDITABLE.has(current.status);
  const pending = current.approvals?.find((step) => step.status === "PENDING");
  const exportable = ["APPROVED", "EXPORT_FAILED"].includes(current.status) && has("FINANCE", "ADMIN");
  const shown = current.items.find((item) => item.draft_id === selected) ?? (assembling ? null : current.items[0]);
  const question = current.approvals
    ?.flatMap((step) => step.actions)
    .filter((a) => a.action === "REQUEST_INFO")
    .at(-1);

  async function exportClaim() {
    setExportError(null);
    try {
      await post(`/claims/${claimId}/export`);
      claim.reload();
    } catch (err) {
      setExportError(err);
    }
  }

  return (
    <>
      <Section title={current.title}>
        <p className="summary">
          <Badge value={current.status} />
          <span>
            {current.item_count} expense{current.item_count === 1 ? "" : "s"} · <Money value={current.total} />
          </span>
          {current.approval_plan.length > 0 && <span>steps {current.approval_plan.join(" → ").toLowerCase()}</span>}
          {current.decision && (
            <span>
              checks <Badge value={current.decision} />
            </span>
          )}
        </p>
        {current.status === "NEEDS_INFO" && question?.comment && (
          <p className="question">
            <strong>Question from your approver:</strong> {question.comment}
          </p>
        )}
        {!assembling && (
          <p>
            Reimbursement: <ReimbursementSummary value={current.reimbursement} />
          </p>
        )}
        {current.export && (
          <p>
            Accounting export <Badge value={current.export.status} />{" "}
            {current.export.external_reference && <code>{current.export.external_reference}</code>}
            {current.export.last_error_code && <span className="muted"> ({current.export.last_error_code})</span>}
          </p>
        )}
        {exportable && (
          <button className="secondary" onClick={() => void exportClaim()}>
            {current.status === "EXPORT_FAILED" ? "Retry export" : "Export to accounting"}
          </button>
        )}
        <ErrorBox error={exportError} />
      </Section>

      {assembling && <Assemble claim={current} onChange={(updated) => claim.setData(updated)} />}

      {pending && canAct(pending, current, me) && (
        <Section title={`Your decision on the whole report (${pending.level.toLowerCase()} step)`}>
          <Decide step={pending} onDone={(updated) => claim.setData(updated)} />
        </Section>
      )}

      {!assembling && (
        <>
          <ItemsTable claim={current} selected={shown?.draft_id ?? null} onSelect={setSelected} />
          {shown && <ItemDetail claim={current} item={shown} />}
        </>
      )}

      {(current.approvals ?? []).length > 0 && (
        <Section title="History">
          <ol className="timeline">
            {(current.approvals ?? []).map((step) => (
              <li key={step.approval_request_id}>
                <Badge value={step.status} /> {step.level.toLowerCase()} step {step.sequence} (submission{" "}
                {step.submission_number}) — {step.approver_user_id ? `approver ${shortId(step.approver_user_id)}` : "finance team"}
                {step.actions.map((action, i) => (
                  <p key={i} className="comment">
                    <strong>{action.action.replaceAll("_", " ").toLowerCase()}</strong>
                    {action.reason_code && ` (${action.reason_code.replaceAll("_", " ").toLowerCase()})`}
                    {action.comment && `: ${action.comment}`}
                  </p>
                ))}
              </li>
            ))}
          </ol>
        </Section>
      )}
    </>
  );
}
