import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, post } from "../api/client";
import type { Claim, Draft } from "../api/types";
import { Badge, ErrorBox, Money, Section, useLoad } from "../components/common";
import { ReceiptUpload } from "../components/ReceiptUpload";

export function newReportTitle(today = new Date()): string {
  return `Expenses ${today.toLocaleString("en-US", { month: "long", year: "numeric" })}`;
}

export function ExpensesPage() {
  const navigate = useNavigate();
  const reports = useLoad(() => api<Claim[]>("/claims"), []);
  const drafts = useLoad(() => api<Draft[]>("/expense-drafts?limit=100"), []);
  const [error, setError] = useState<unknown>(null);
  const loose = (drafts.data ?? []).filter((d) => d.claim_id === null);

  async function newReport() {
    setError(null);
    try {
      const report = await post<Claim>("/claims", { title: newReportTitle() });
      navigate(`/claims/${report.claim_id}`);
    } catch (err) {
      setError(err);
    }
  }

  return (
    <>
      <Section title="My expense reports">
        <div className="actions">
          <button onClick={() => void newReport()}>New expense report</button>
        </div>
        <ErrorBox error={error ?? reports.error} />
        {reports.data && reports.data.length === 0 && (
          <p className="muted">No reports yet. Start one, add your receipts, then submit it.</p>
        )}
        {reports.data && reports.data.length > 0 && (
          <table className="responsive">
            <thead>
              <tr>
                <th>Report</th>
                <th>Expenses</th>
                <th>Total</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {reports.data.map((report) => (
                <tr key={report.claim_id}>
                  <td data-label="Report">
                    <Link to={`/claims/${report.claim_id}`}>{report.title}</Link>
                  </td>
                  <td data-label="Expenses">{report.item_count}</td>
                  <td data-label="Total">
                    <Money value={report.total} />
                  </td>
                  <td data-label="Status">
                    <Badge value={report.status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>
      <Section title="Expenses not in a report">
        <ReceiptUpload onReady={(draftId) => navigate(`/drafts/${draftId}`)} />
        <ErrorBox error={drafts.error} />
        {drafts.data && loose.length === 0 && <p className="muted">Every expense is in a report.</p>}
        {loose.length > 0 && (
          <table className="responsive">
            <thead>
              <tr>
                <th>Date</th>
                <th>Merchant</th>
                <th>Amount</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {loose.map((draft) => (
                <tr key={draft.draft_id}>
                  <td data-label="Date">{draft.transaction_date ?? "—"}</td>
                  <td data-label="Merchant">
                    <Link to={`/drafts/${draft.draft_id}`}>{draft.merchant ?? "(unknown merchant)"}</Link>
                  </td>
                  <td data-label="Amount">
                    <Money value={draft.amount} />
                  </td>
                  <td data-label="Status">
                    <Badge value={draft.status} />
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
