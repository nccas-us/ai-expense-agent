import { useEffect, useState, type ReactNode } from "react";
import { ApiError } from "../api/client";
import type { MoneyValue } from "../api/types";

export function Money({ value }: { value: MoneyValue | null | undefined }) {
  if (!value) return <span className="muted">—</span>;
  return (
    <span className="money">
      {value.amount} {value.currency}
    </span>
  );
}

const TONE: Record<string, string> = {
  ACTIVE: "ok",
  INVITED: "info",
  DISABLED: "bad",
  READY: "ok",
  APPROVED: "ok",
  EXPORTED: "ok",
  AUTO_PROCESS: "ok",
  PASS: "ok",
  SUCCEEDED: "ok",
  PENDING_APPROVAL: "info",
  PENDING: "info",
  EXPORT_PENDING: "info",
  RUNNING: "info",
  NEEDS_INFO: "warn",
  REVIEW: "warn",
  WARN: "warn",
  INFO_REQUESTED: "warn",
  RETRY_WAIT: "warn",
  MEDIUM: "warn",
  HIGH: "bad",
  REJECTED: "bad",
  REJECT_RECOMMENDATION: "bad",
  FAIL: "bad",
  FAILED: "bad",
  EXPORT_FAILED: "bad",
  DEFINITIVE: "bad",
};

export function Badge({ value }: { value: string | null | undefined }) {
  if (!value) return null;
  return <span className={`badge ${TONE[value] ?? "neutral"}`}>{value.replaceAll("_", " ")}</span>;
}

export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null;
  const message =
    error instanceof ApiError ? `${error.message} (${error.code})` : "Something went wrong.";
  return (
    <p role="alert" className="error">
      {message}
    </p>
  );
}

export function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="card">
      <h2>{title}</h2>
      {children}
    </section>
  );
}

/** Load data once per `deps` change; `reload` refetches. Errors are kept for display. */
export function useLoad<T>(load: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    let live = true;
    setError(null);
    load()
      .then((value) => live && setData(value))
      .catch((err: unknown) => live && setError(err));
    return () => {
      live = false;
    };
  }, [...deps, version]);
  return { data, error, reload: () => setVersion((v) => v + 1), setData };
}

export function shortId(id: string | null | undefined): string {
  return id ? id.slice(0, 8) : "—";
}

type Sourced = "merchant" | "transaction_date" | "amount";

/** How the claimed value compares with what was read from the receipt: an employee edit is
 * only worth highlighting when it actually differs (DESIGN §5, "employee edits highlighted"). */
export function compareToReceipt(
  field: Sourced,
  value: { merchant: string | null; transaction_date: string | null; amount: MoneyValue | null },
  extraction: { merchant: string | null; transaction_date: string | null; total: MoneyValue | null } | null,
): "same" | "changed" | "unknown" {
  if (!extraction) return "unknown";
  if (field === "amount") {
    const a = value.amount;
    const b = extraction.total;
    if (!a || !b) return a === b ? "same" : "changed";
    return Number(a.amount) === Number(b.amount) && a.currency === b.currency ? "same" : "changed";
  }
  return (value[field] ?? null) === (extraction[field] ?? null) ? "same" : "changed";
}
