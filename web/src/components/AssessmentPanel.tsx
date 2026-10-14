import type { Assessment } from "../api/types";
import { Badge } from "./common";

export function AssessmentPanel({ assessment }: { assessment: Assessment }) {
  return (
    <div className="assessment">
      <p>
        Decision <Badge value={assessment.decision} />
        {assessment.stale && <span className="muted"> (out of date: run the check again)</span>}
      </p>
      {assessment.reason_codes.length > 0 && (
        <p>
          Why:{" "}
          {assessment.reason_codes.map((code) => (
            <Badge key={code} value={code} />
          ))}
        </p>
      )}
      {assessment.required_approvals.length > 0 && (
        <p>Needs approval by: {assessment.required_approvals.join(", ").toLowerCase()}</p>
      )}
      {assessment.policy ? (
        <table className="responsive">
          <caption>
            Policy {assessment.policy.name} v{assessment.policy.version}{" "}
            <Badge value={assessment.policy.status} />
          </caption>
          <thead>
            <tr>
              <th>Rule</th>
              <th>Result</th>
              <th>Explanation</th>
            </tr>
          </thead>
          <tbody>
            {assessment.policy.results.map((rule) => (
              <tr key={rule.rule_id}>
                <td data-label="Rule">{rule.rule_code}</td>
                <td data-label="Result">
                  <Badge value={rule.result} />
                </td>
                <td data-label="Explanation">{rule.message}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="muted">No active policy set.</p>
      )}
      {assessment.duplicates.length > 0 && (
        <table className="responsive">
          <caption>Possible duplicates</caption>
          <thead>
            <tr>
              <th>Strength</th>
              <th>Matching</th>
              <th>Other expense</th>
            </tr>
          </thead>
          <tbody>
            {assessment.duplicates.map((dup, index) => (
              <tr key={dup.candidate_draft_id ?? index}>
                <td data-label="Strength">
                  <Badge value={dup.strength} />
                </td>
                <td data-label="Matching">{dup.signals.map((s) => s.replace("SAME_", "").toLowerCase()).join(", ")}</td>
                <td data-label="Other expense">{dup.candidate_draft_id ? dup.candidate_draft_id.slice(0, 8) : "another employee's"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
