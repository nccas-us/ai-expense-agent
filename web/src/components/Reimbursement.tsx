import { useState } from "react";
import type { Reimbursement } from "../api/types";

export interface ReimbursementInput {
  method: "ZELLE" | "CHECK";
  zelle_account?: string;
  check_payable_to?: string;
  mailing_address?: {
    line1: string;
    line2: string | null;
    city: string;
    state: string;
    postal_code: string;
  };
}

interface Fields {
  method: "ZELLE" | "CHECK" | "";
  zelle: string;
  payee: string;
  line1: string;
  line2: string;
  city: string;
  state: string;
  postal: string;
}

function fromSaved(saved: Reimbursement | null | undefined): Fields {
  return {
    method: saved?.method ?? "",
    zelle: saved?.zelle_account ?? "",
    payee: saved?.check_payable_to ?? "",
    line1: saved?.check_address?.line1 ?? "",
    line2: saved?.check_address?.line2 ?? "",
    city: saved?.check_address?.city ?? "",
    state: saved?.check_address?.state ?? "",
    postal: saved?.check_address?.postal_code ?? "",
  };
}

/** The request body for the fields, or null when nothing is chosen. The server validates
 * (email or US mobile for Zelle; payee and a US address for checks) and names the bad field. */
export function toInput(fields: Fields): ReimbursementInput | null {
  if (fields.method === "ZELLE") return { method: "ZELLE", zelle_account: fields.zelle.trim() };
  if (fields.method === "CHECK") {
    return {
      method: "CHECK",
      check_payable_to: fields.payee.trim(),
      mailing_address: {
        line1: fields.line1.trim(),
        line2: fields.line2.trim() || null,
        city: fields.city.trim(),
        state: fields.state.trim().toUpperCase(),
        postal_code: fields.postal.trim(),
      },
    };
  }
  return null;
}

export function ReimbursementForm({
  saved,
  disabled,
  onSave,
  errorField,
}: {
  saved: Reimbursement | null | undefined;
  disabled?: boolean;
  onSave: (input: ReimbursementInput) => void;
  /** The field the server rejected, to highlight. */
  errorField?: string | null;
}) {
  const [fields, setFields] = useState<Fields>(() => fromSaved(saved));
  const set = (key: keyof Fields) => (e: { target: { value: string } }) =>
    setFields({ ...fields, [key]: e.target.value });
  const bad = (name: string) => (errorField === name ? "invalid" : undefined);
  const input = toInput(fields);

  return (
    <fieldset className="reimbursement" disabled={disabled}>
      <legend>How do you want to be reimbursed?</legend>
      <div className="choices" role="radiogroup" aria-label="Reimbursement method">
        <label className="choice">
          <input
            type="radio"
            name="method"
            checked={fields.method === "ZELLE"}
            onChange={() => setFields({ ...fields, method: "ZELLE" })}
          />
          Zelle
        </label>
        <label className="choice">
          <input
            type="radio"
            name="method"
            checked={fields.method === "CHECK"}
            onChange={() => setFields({ ...fields, method: "CHECK" })}
          />
          Check by mail
        </label>
      </div>
      {fields.method === "ZELLE" && (
        <label>
          Zelle email or US mobile number
          <input
            className={bad("zelle_account")}
            value={fields.zelle}
            onChange={set("zelle")}
            inputMode="email"
            autoComplete="email"
            maxLength={254}
          />
        </label>
      )}
      {fields.method === "CHECK" && (
        <>
          <label>
            Make the check payable to
            <input className={bad("check_payable_to")} value={fields.payee} onChange={set("payee")} autoComplete="name" maxLength={200} />
          </label>
          <label>
            Mailing address
            <input className={bad("line1")} value={fields.line1} onChange={set("line1")} autoComplete="address-line1" maxLength={200} placeholder="Street address" />
          </label>
          <label>
            Apartment, suite (optional)
            <input value={fields.line2} onChange={set("line2")} autoComplete="address-line2" maxLength={200} />
          </label>
          <div className="row wrap">
            <label className="grow">
              City
              <input className={bad("city")} value={fields.city} onChange={set("city")} autoComplete="address-level2" maxLength={100} />
            </label>
            <label>
              State
              <input className={`state ${bad("state") ?? ""}`} value={fields.state} onChange={set("state")} autoComplete="address-level1" maxLength={2} placeholder="CA" />
            </label>
            <label>
              ZIP
              <input className={`zip ${bad("postal_code") ?? ""}`} value={fields.postal} onChange={set("postal")} autoComplete="postal-code" inputMode="numeric" maxLength={10} />
            </label>
          </div>
        </>
      )}
      {input && (
        <button type="button" className="secondary" onClick={() => onSave(input)}>
          Save payment details
        </button>
      )}
    </fieldset>
  );
}

export function ReimbursementSummary({ value }: { value: Reimbursement }) {
  if (!value.method) return <span className="muted">not chosen yet</span>;
  if (!value.details_visible) return <span>{value.method === "ZELLE" ? "Zelle" : "Check by mail"}</span>;
  if (value.method === "ZELLE") return <span>Zelle to {value.zelle_account}</span>;
  const a = value.check_address;
  return (
    <span>
      Check payable to {value.check_payable_to}
      {a && (
        <>
          , mailed to {a.line1}
          {a.line2 ? `, ${a.line2}` : ""}, {a.city}, {a.state} {a.postal_code}
        </>
      )}
    </span>
  );
}
