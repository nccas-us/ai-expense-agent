import { useState } from "react";
import { api, ApiError, post } from "../api/client";
import type { PolicySet } from "../api/types";
import { Badge, ErrorBox, Section, useLoad } from "../components/common";

// A starting point for administrators; the server validates every rule (API_SPEC §9).
export const TEMPLATE = JSON.stringify(
  {
    name: "Default",
    description: "Company expense policy",
    rules: [
      {
        rule_type: "CATEGORY_AMOUNT_LIMIT",
        rule_code: "meal-max",
        category_codes: ["MEALS"],
        limits: { USD: "75.00" },
        outcome: "WARN",
        approval_level: "MANAGER",
      },
      { rule_type: "EXPENSE_AGE_LIMIT", rule_code: "age-90", max_age_days: 90, outcome: "FAIL" },
      {
        rule_type: "APPROVAL_THRESHOLD",
        rule_code: "finance-1000",
        approval_level: "FINANCE",
        limits: { USD: "1000.00" },
      },
    ],
  },
  null,
  2,
);

/** The server's field-level validation errors, as "rules.0.limits: message" lines. */
export function validationText(error: unknown): string | null {
  if (!(error instanceof ApiError) || error.code !== "VALIDATION_ERROR") return null;
  const errors = (error.details.errors ?? []) as { loc: (string | number)[]; msg: string }[];
  return errors.map((e) => `${e.loc.slice(1).join(".")}: ${e.msg}`).join("\n") || null;
}

interface Report {
  valid: boolean;
  errors: { rule_code: string; message: string }[];
}

export function PolicySetsPage() {
  const sets = useLoad(() => api<PolicySet[]>("/policy-sets"), []);
  const [text, setText] = useState(TEMPLATE);
  const [selected, setSelected] = useState<PolicySet | null>(null);
  const [report, setReport] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  async function run(action: () => Promise<void>) {
    setError(null);
    setReport(null);
    try {
      await action();
    } catch (err) {
      setError(err);
    }
  }

  const create = () =>
    run(async () => {
      let body: unknown;
      try {
        body = JSON.parse(text);
      } catch {
        setReport("Not valid JSON.");
        return;
      }
      setSelected(await post<PolicySet>("/policy-sets", body));
      sets.reload();
    });

  const open = (id: string) => run(async () => setSelected(await api<PolicySet>(`/policy-sets/${id}`)));

  const validate = (id: string) =>
    run(async () => {
      const result = await post<Report>(`/policy-sets/${id}/validate`);
      setReport(
        result.valid
          ? "Valid: ready to activate."
          : result.errors.map((e) => `${e.rule_code}: ${e.message}`).join("\n"),
      );
    });

  const activate = (id: string) =>
    run(async () => {
      setSelected(await post<PolicySet>(`/policy-sets/${id}/activate`));
      sets.reload();
    });

  const details = validationText(error);

  return (
    <>
      <Section title="Policy versions">
        <ErrorBox error={sets.error} />
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Version</th>
              <th>Status</th>
              <th>Rules</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {(sets.data ?? []).map((set) => (
              <tr key={set.policy_set_id}>
                <td>{set.name}</td>
                <td>{set.version}</td>
                <td>
                  <Badge value={set.status} />
                </td>
                <td>{set.rule_count}</td>
                <td className="actions">
                  <button className="link" onClick={() => void open(set.policy_set_id)}>
                    view
                  </button>
                  <button className="link" onClick={() => void validate(set.policy_set_id)}>
                    validate
                  </button>
                  {set.status !== "ACTIVE" && (
                    <button className="link" onClick={() => void activate(set.policy_set_id)}>
                      activate
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {report && <pre className="report">{report}</pre>}
        <ErrorBox error={error} />
        {details && <pre className="report">{details}</pre>}
      </Section>
      {selected?.rules && (
        <Section title={`${selected.name} v${selected.version}`}>
          <pre className="report">
            {JSON.stringify(
              selected.rules.map((r) => r.configuration),
              null,
              2,
            )}
          </pre>
        </Section>
      )}
      <Section title="New version">
        <p className="muted">
          Sets are never edited: saving creates the next version of the name as a draft. It takes
          effect only when activated.
        </p>
        <textarea
          aria-label="Policy set JSON"
          rows={18}
          value={text}
          onChange={(e) => setText(e.target.value)}
          spellCheck={false}
        />
        <button onClick={() => void create()}>Create draft version</button>
      </Section>
    </>
  );
}
