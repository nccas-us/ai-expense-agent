import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, post } from "../api/client";
import type { ApprovalStep, Assessment, Claim, Draft, Extraction } from "../api/types";
import { AssessmentPanel } from "../components/AssessmentPanel";
import { Badge, compareToReceipt, ErrorBox, Money, Section, shortId, useLoad } from "../components/common";
import { ReceiptViewer } from "../components/ReceiptViewer";
import { useSession } from "../auth";

const REJECTION_REASONS = [
  "NOT_BUSINESS_RELATED",
  "POLICY_VIOLATION",
  "DUPLICATE",
  "INSUFFICIENT_DOCUMENTATION",
  "OTHER",
] as const;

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

function Evidence({ claim }: { claim: Claim }) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const [extraction, setExtraction] = useState<Extraction | null>(null);
  useEffect(() => {
    api<Draft>(`/expense-drafts/${claim.draft_id}`).then(setDraft, () => setDraft(null));
    api<Extraction>(`/receipts/${claim.receipt_id}/extraction`).then(setExtraction, () => setExtraction(null));
  }, [claim.draft_id, claim.receipt_id]);

  const rows: [string, string, React.ReactNode, string | null | undefined, number | undefined][] = [
    ["merchant", "Merchant", claim.merchant, extraction?.merchant, extraction?.confidence.merchant],
    ["transaction_date", "Date", claim.transaction_date, extraction?.transaction_date, extraction?.confidence.transaction_date],
    [
      "amount",
      "Amount",
      <Money value={claim.amount} />,
      extraction?.total ? `${extraction.total.amount} ${extraction.total.currency}` : null,
      extraction?.confidence.total,
    ],
  ];
  return (
    <table className="evidence">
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
          const comparison = compareToReceipt(
            key as "merchant" | "transaction_date" | "amount",
            claim,
            extraction,
          );
          const changed = byEmployee && comparison !== "same";
          return (
            <tr key={key} className={changed ? "edited" : undefined}>
              <td>{label}</td>
              <td>
                {value}
                {changed && <span className="source employee">changed by employee</span>}
                {byEmployee && !changed && <span className="source">confirmed by employee</span>}
              </td>
              <td>
                {extracted ?? <span className="muted">—</span>}
                {confidence !== undefined && <span className="muted"> ({Math.round(confidence * 100)}%)</span>}
              </td>
            </tr>
          );
        })}
        <tr>
          <td>Purpose</td>
          <td colSpan={2}>{claim.business_purpose}</td>
        </tr>
        {(claim.project_code || claim.client_name) && (
          <tr>
            <td>Project / client</td>
            <td colSpan={2}>
              {claim.project_code ?? "—"} / {claim.client_name ?? "—"}
            </td>
          </tr>
        )}
        {draft?.category_source && (
          <tr>
            <td>Category set by</td>
            <td colSpan={2}>{draft.category_source.replaceAll("_", " ").toLowerCase()}</td>
          </tr>
        )}
      </tbody>
    </table>
  );
}

function Actions({ step, onDone }: { step: ApprovalStep; onDone: (claim: Claim) => void }) {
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

export function ClaimPage() {
  const { claimId = "" } = useParams();
  const { me, has } = useSession();
  const claim = useLoad(() => api<Claim>(`/claims/${claimId}`), [claimId]);
  const assessment = useLoad(() => api<Assessment>(`/claims/${claimId}/assessment`), [claimId]);
  const [exportError, setExportError] = useState<unknown>(null);

  if (claim.error) return <ErrorBox error={claim.error} />;
  if (!claim.data) return <p className="muted">Loading…</p>;
  const current = claim.data;
  const pending = current.approvals?.find((step) => step.status === "PENDING");
  const exportable = ["APPROVED", "EXPORT_FAILED"].includes(current.status) && has("FINANCE", "ADMIN");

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
    <div className="split">
      <div>
        <Section title={`Claim ${shortId(current.claim_id)}`}>
          <p>
            <Badge value={current.status} /> submission {current.submission_number} · steps{" "}
            {current.approval_plan.join(" → ").toLowerCase()}
            {current.employee_user_id === me?.user_id && (
              <>
                {" · "}
                <Link to={`/drafts/${current.draft_id}`}>open draft</Link>
              </>
            )}
          </p>
          <Evidence claim={current} />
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
        {pending && canAct(pending, current, me) && (
          <Section title={`Your decision (${pending.level.toLowerCase()} step)`}>
            <Actions step={pending} onDone={(updated) => claim.setData(updated)} />
          </Section>
        )}
        <Section title="Checks">
          {assessment.data ? <AssessmentPanel assessment={assessment.data} /> : <ErrorBox error={assessment.error} />}
        </Section>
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
      </div>
      <Section title="Receipt">
        <ReceiptViewer receiptId={current.receipt_id} />
      </Section>
    </div>
  );
}
