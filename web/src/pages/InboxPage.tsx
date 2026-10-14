import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { InboxItem } from "../api/types";
import { Badge, ErrorBox, Money, Section, shortId, useLoad } from "../components/common";

export function InboxPage() {
  const inbox = useLoad(() => api<InboxItem[]>("/approvals/inbox"), []);
  return (
    <Section title="Waiting for my approval">
      <ErrorBox error={inbox.error} />
      {inbox.data && inbox.data.length === 0 && <p className="muted">Nothing to review.</p>}
      {inbox.data && inbox.data.length > 0 && (
        <table className="responsive">
          <thead>
            <tr>
              <th>Requested</th>
              <th>Report</th>
              <th>Employee</th>
              <th>Total</th>
              <th>Step</th>
              <th>Checks</th>
            </tr>
          </thead>
          <tbody>
            {inbox.data.map((item) => (
              <tr key={item.approval_request_id}>
                <td data-label="Requested">{item.requested_at.slice(0, 10)}</td>
                <td data-label="Report">
                  <Link to={`/claims/${item.claim_id}`}>{item.title}</Link>{" "}
                  <span className="muted">
                    ({item.item_count} expense{item.item_count === 1 ? "" : "s"})
                  </span>
                </td>
                <td data-label="Employee">{shortId(item.employee_user_id)}</td>
                <td data-label="Total">
                  <Money value={item.total} />
                </td>
                <td data-label="Step">{item.level.toLowerCase()}</td>
                <td data-label="Checks">
                  <Badge value={item.decision} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Section>
  );
}
