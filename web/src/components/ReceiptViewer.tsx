import { useEffect, useState } from "react";
import { request } from "../api/client";
import { ErrorBox } from "./common";

/** The receipt file, fetched with the bearer token (an <img src> can't send one) and shown
 * from a short-lived object URL that is revoked when the view goes away. */
export function ReceiptViewer({ receiptId }: { receiptId: string }) {
  const [file, setFile] = useState<{ url: string; type: string } | null>(null);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    let url: string | null = null;
    let live = true;
    request(`/receipts/${receiptId}/content`)
      .then((response) => response.blob())
      .then((blob) => {
        if (!live) return;
        url = URL.createObjectURL(blob);
        setFile({ url, type: blob.type });
      })
      .catch((err: unknown) => live && setError(err));
    return () => {
      live = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [receiptId]);

  if (error) return <ErrorBox error={error} />;
  if (!file) return <p className="muted">Loading receipt…</p>;
  if (file.type === "application/pdf") {
    return (
      <object className="receipt" data={file.url} type="application/pdf" aria-label="Receipt">
        <a href={file.url} target="_blank" rel="noreferrer">
          Open the receipt PDF
        </a>
      </object>
    );
  }
  return <img className="receipt" src={file.url} alt="Receipt" />;
}
