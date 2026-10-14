import { useState, type ChangeEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, ApiError, request } from "../api/client";
import type { Draft, Receipt, ReceiptUpload } from "../api/types";
import { Badge, ErrorBox, Money, Section, useLoad } from "../components/common";

const POLL_MS = 1500;
const POLL_LIMIT = 80; // about two minutes

function sleep(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function ExpensesPage() {
  const navigate = useNavigate();
  const drafts = useLoad(() => api<Draft[]>("/expense-drafts"), []);
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  async function upload(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setError(null);
    setStatus("Uploading…");
    try {
      const form = new FormData();
      form.append("file", file);
      const response = await request("/receipts", {
        method: "POST",
        body: form,
        // A retried upload of the same pick returns the same receipt (API_SPEC §4).
        headers: { "Idempotency-Key": crypto.randomUUID() },
      });
      const uploaded = (await response.json()) as ReceiptUpload;
      setStatus("Reading the receipt… (the worker must be running)");
      for (let attempt = 0; attempt < POLL_LIMIT; attempt += 1) {
        const receipt = await api<Receipt>(`/receipts/${uploaded.receipt_id}`);
        if (receipt.expense_draft_id) {
          navigate(`/drafts/${receipt.expense_draft_id}`);
          return;
        }
        if (receipt.processing.status === "FAILED") {
          throw new ApiError(
            422,
            receipt.processing.last_error_code ?? "EXTRACTION_FAILED",
            "The receipt could not be read.",
          );
        }
        await sleep(POLL_MS);
      }
      setStatus("Still processing. It will appear in the list when it's ready.");
      drafts.reload();
    } catch (err) {
      setStatus(null);
      setError(err);
    }
  }

  return (
    <>
      <Section title="Add a receipt">
        <label className="upload">
          Choose a photo or PDF (JPEG, PNG or PDF)
          <input type="file" accept="image/jpeg,image/png,application/pdf" onChange={(e) => void upload(e)} />
        </label>
        {status && <p className="muted">{status}</p>}
        <ErrorBox error={error} />
      </Section>
      <Section title="My expenses">
        <ErrorBox error={drafts.error} />
        {drafts.data && drafts.data.length === 0 && <p className="muted">No expenses yet.</p>}
        {drafts.data && drafts.data.length > 0 && (
          <table>
            <thead>
              <tr>
                <th>Date</th>
                <th>Merchant</th>
                <th>Amount</th>
                <th>Draft</th>
                <th>Claim</th>
              </tr>
            </thead>
            <tbody>
              {drafts.data.map((draft) => (
                <tr key={draft.draft_id}>
                  <td>{draft.transaction_date ?? "—"}</td>
                  <td>
                    <Link to={`/drafts/${draft.draft_id}`}>{draft.merchant ?? "(unknown merchant)"}</Link>
                  </td>
                  <td>
                    <Money value={draft.amount} />
                  </td>
                  <td>
                    <Badge value={draft.status} />
                  </td>
                  <td>
                    {draft.claim_id ? (
                      <Link to={`/claims/${draft.claim_id}`}>
                        <Badge value={draft.claim_status} />
                      </Link>
                    ) : (
                      <span className="muted">not submitted</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>
    </>
  );
}
