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
        <table>
          <thead>
            <tr>
              <th>Requested</th>
              <th>Employee</th>
              <th>Merchant</th>
              <th>Amount</th>
              <th>Step</th>
              <th>Checks</th>
            </tr>
          </thead>
          <tbody>
            {inbox.data.map((item) => (
              <tr key={item.approval_request_id}>
                <td>{item.requested_at.slice(0, 10)}</td>
                <td>{shortId(item.employee_user_id)}</td>
                <td>
                  <Link to={`/claims/${item.claim_id}`}>{item.merchant}</Link>
                </td>
                <td>
                  <Money value={item.amount} />
                </td>
                <td>{item.level.toLowerCase()}</td>
                <td>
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
