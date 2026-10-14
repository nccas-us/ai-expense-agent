import { useState } from "react";
import { api, put, request } from "../api/client";
import type { ApproverAssignment } from "../api/types";
import { ErrorBox, Section, useLoad } from "../components/common";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function ApproversPage() {
  const assignments = useLoad(() => api<ApproverAssignment[]>("/approver-assignments"), []);
  const [employee, setEmployee] = useState("");
  const [approver, setApprover] = useState("");
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  async function assign(event: { preventDefault(): void }) {
    event.preventDefault();
    setError(null);
    setNote(null);
    try {
      const result = await put<ApproverAssignment>(`/approver-assignments/${employee.trim()}`, {
        approver_user_id: approver.trim(),
      });
      setNote(
        result.reassigned_request_count
          ? `${result.reassigned_request_count} open step(s) moved to the new approver.`
          : "Saved.",
      );
      assignments.reload();
    } catch (err) {
      setError(err);
    }
  }

  async function remove(employeeId: string) {
    setError(null);
    try {
      await request(`/approver-assignments/${employeeId}`, { method: "DELETE" });
      assignments.reload();
    } catch (err) {
      setError(err);
    }
  }

  return (
    <>
      <Section title="Assign an approver">
        <p className="muted">
          User IDs come from your identity provider (development: the user_id values in
          DEV_AUTH_TOKENS).
        </p>
        <form onSubmit={(e) => void assign(e)} className="row-form">
          <input
            placeholder="Employee user ID"
            value={employee}
            onChange={(e) => setEmployee(e.target.value)}
            aria-label="Employee user ID"
          />
          <input
            placeholder="Approver user ID"
            value={approver}
            onChange={(e) => setApprover(e.target.value)}
            aria-label="Approver user ID"
          />
          <button type="submit" disabled={!UUID.test(employee.trim()) || !UUID.test(approver.trim())}>
            Assign
          </button>
        </form>
        {note && <p className="muted">{note}</p>}
        <ErrorBox error={error} />
      </Section>
      <Section title="Assignments">
        <ErrorBox error={assignments.error} />
        <table>
          <thead>
            <tr>
              <th>Employee</th>
              <th>Approver</th>
              <th>Updated</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {(assignments.data ?? []).map((row) => (
              <tr key={row.employee_user_id}>
                <td>
                  <code>{row.employee_user_id}</code>
                </td>
                <td>
                  <code>{row.approver_user_id}</code>
                </td>
                <td>{row.updated_at.slice(0, 10)}</td>
                <td>
                  <button className="link" onClick={() => void remove(row.employee_user_id)}>
                    remove
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Section>
    </>
  );
}
