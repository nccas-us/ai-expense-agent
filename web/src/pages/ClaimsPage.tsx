import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { Claim, ClaimStatus } from "../api/types";
import { Badge, ErrorBox, Money, Section, shortId, useLoad } from "../components/common";

const STATUSES: ClaimStatus[] = [
  "DRAFT",
  "PENDING_APPROVAL",
  "NEEDS_INFO",
  "APPROVED",
  "REJECTED",
  "EXPORT_PENDING",
  "EXPORTED",
  "EXPORT_FAILED",
];

export function ClaimsPage() {
  const [status, setStatus] = useState<string>("");
  const claims = useLoad(
    () => api<Claim[]>(`/claims?limit=100${status ? `&status=${status}` : ""}`),
    [status],
  );
  return (
    <Section title="Expense reports">
      <label className="inline">
        Status{" "}
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">all</option>
          {STATUSES.map((s) => (
            <option key={s} value={s}>
              {s.replaceAll("_", " ").toLowerCase()}
            </option>
          ))}
        </select>
      </label>
      <ErrorBox error={claims.error} />
      {claims.data && (
        <table className="responsive">
          <thead>
            <tr>
              <th>Submitted</th>
              <th>Report</th>
              <th>Employee</th>
              <th>Total</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {claims.data.map((claim) => (
              <tr key={claim.claim_id}>
                <td data-label="Submitted">{claim.submitted_at?.slice(0, 10) ?? "not yet"}</td>
                <td data-label="Report">
                  <Link to={`/claims/${claim.claim_id}`}>{claim.title}</Link>{" "}
                  <span className="muted">({claim.item_count})</span>
                </td>
                <td data-label="Employee">{shortId(claim.employee_user_id)}</td>
                <td data-label="Total">
                  <Money value={claim.total} />
                </td>
                <td data-label="Status">
                  <Badge value={claim.status} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Section>
  );
}
