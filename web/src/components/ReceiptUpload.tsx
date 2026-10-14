import { useState, type ChangeEvent } from "react";
import { api, ApiError, request } from "../api/client";
import type { Receipt, ReceiptUpload as Uploaded } from "../api/types";
import { ErrorBox } from "./common";

const POLL_MS = 1500;
const POLL_LIMIT = 80; // about two minutes

function sleep(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** Upload a receipt and wait until the worker has turned it into an expense draft.
 * On phones the picker offers the camera; JPEG is listed explicitly so iOS converts HEIC
 * photos to JPEG (the API accepts JPEG, PNG and PDF). */
export function ReceiptUpload({
  label = "Add a receipt (photo or PDF)",
  onReady,
}: {
  label?: string;
  onReady: (draftId: string) => void | Promise<void>;
}) {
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
      const uploaded = (await response.json()) as Uploaded;
      setStatus("Reading the receipt…");
      for (let attempt = 0; attempt < POLL_LIMIT; attempt += 1) {
        const receipt = await api<Receipt>(`/receipts/${uploaded.receipt_id}`);
        if (receipt.expense_draft_id) {
          setStatus(null);
          await onReady(receipt.expense_draft_id);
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
      setStatus("Still processing. It will appear in your expenses when it's ready.");
    } catch (err) {
      setStatus(null);
      setError(err);
    }
  }

  return (
    <div className="upload">
      <label className="button-like">
        {label}
        <input
          type="file"
          accept="image/jpeg,image/png,application/pdf"
          onChange={(e) => void upload(e)}
          disabled={status !== null}
        />
      </label>
      {status && <p className="muted">{status}</p>}
      <ErrorBox error={error} />
    </div>
  );
}
