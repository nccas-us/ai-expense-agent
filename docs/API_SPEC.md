# Initial REST API Specification

Base path: `/api/v1`

This is a design contract. Implemented endpoints are marked **(implemented)**; for those, FastAPI's OpenAPI (`/openapi.json`, `/docs`) is the executable specification. Unmarked endpoints are still design only.

## 1. Conventions
- Authentication: `Authorization: Bearer <token>` on every endpoint except health. Missing, malformed or unknown tokens all return `401 AUTHENTICATION_REQUIRED` with `WWW-Authenticate: Bearer`. Until OIDC lands, tokens come from the development stub (ADR-007).
- Resources the caller may not access return `404 NOT_FOUND`, identical to a missing resource, so IDs can't be probed. `403 FORBIDDEN` is used only when the caller's role can never perform the action, such as a non-employee uploading.
- JSON uses `snake_case` initially for direct Python model consistency.
- Dates use ISO-8601.
- Money is transmitted as a decimal string plus currency.
- Write operations that may be retried accept `Idempotency-Key`.
- Every response includes/propagates a request/correlation ID header.
- Authorization is organization-scoped.

## 2. Error Shape
```json
{
  "error": {
    "code": "INVALID_STATE_TRANSITION",
    "message": "Claim cannot be submitted from APPROVED state.",
    "details": {},
    "request_id": "..."
  }
}
```

`request_id` matches the `X-Request-ID` response header. Validation errors (`422 VALIDATION_ERROR`) list `details.errors[]` as `{loc, msg, type}` and never echo submitted values.

Error codes in use:

| HTTP | Code | When |
|---|---|---|
| 401 | `AUTHENTICATION_REQUIRED` | Missing, malformed or unknown bearer token |
| 403 | `FORBIDDEN` | Role can never perform the action |
| 404 | `NOT_FOUND` | Missing **or** not authorized |
| 404 | `EXTRACTION_NOT_AVAILABLE` | Receipt is visible to the caller but has no extraction yet (`details.processing_status`) |
| 409 | `IDEMPOTENCY_KEY_REUSED` | Same `Idempotency-Key`, different request body |
| 413 | `RECEIPT_TOO_LARGE` | Upload over `MAX_UPLOAD_BYTES` (`details.max_bytes`) |
| 415 | `UNSUPPORTED_RECEIPT_TYPE` | Not JPEG/PNG/PDF by magic bytes, or declared type/extension contradicts contents |
| 422 | `EMPTY_RECEIPT` | Zero-byte upload |
| 422 | `VALIDATION_ERROR` | Malformed request (missing field, bad UUID, bad header) |
| 503 | `STORAGE_UNAVAILABLE` | Object storage write failed; nothing was persisted |

## 3. Health
### GET `/health` (implemented)
Process liveness. Never touches dependencies. `200 {"status": "ok"}`.

### GET `/ready` (implemented)
`200 {"status": "ready", "checks": {"database": "ok"}}`, or `503` with `"not_ready"` and the failing check marked `"error"`. Bounded by `DATABASE_CONNECT_TIMEOUT_SECONDS`.

## 4. Receipts
### POST `/receipts` (implemented)
Multipart upload with one field, `file`. Requires the `EMPLOYEE` role; the owner and organization come from the token, never the request.

Validation: magic bytes must identify JPEG, PNG or PDF. A specific declared `Content-Type` and the filename extension, if present, must agree with the contents. `application/octet-stream` or a missing type is accepted. Size limit: `MAX_UPLOAD_BYTES` (default 10 MiB).

Optional header `Idempotency-Key` (1–128 chars of `A-Z a-z 0-9 . _ : -`), scoped per user:
- Same key, same file bytes: returns the original `202` body; nothing new is written.
- Same key, different file: `409 IDEMPOTENCY_KEY_REUSED`.
- No key: every upload creates a new receipt.

Response `202 Accepted`:
```json
{
  "receipt_id": "uuid",
  "processing_job_id": "uuid",
  "status": "PENDING",
  "exact_duplicate_detected": false
}
```

`status` is the extraction job status. `exact_duplicate_detected` is `true` when an earlier receipt in the same organization has an identical SHA-256, whoever uploaded it. The upload is still accepted: duplicates are flagged for review, never discarded (ARCHITECTURE §11). The matching receipt IDs are recorded in the `RECEIPT_UPLOADED` audit event, not returned, because they may belong to another employee.

### GET `/receipts/{receipt_id}` (implemented)
Visible to the owner, and to `FINANCE`, `ADMIN` and `AUDITOR` in the same organization.
```json
{
  "receipt_id": "uuid",
  "owner_user_id": "uuid",
  "content_type": "application/pdf",
  "size_bytes": 48213,
  "sha256": "hex",
  "upload_status": "STORED",
  "created_at": "2026-10-11T06:13:18.708150Z",
  "processing": {"job_id": "uuid", "job_type": "RECEIPT_EXTRACTION", "status": "PENDING", "attempt_count": 0, "last_error_code": null}
}
```

### GET `/receipts/{receipt_id}/extraction` (implemented)
Latest schema-validated extraction (ADR-009). Same visibility as `GET /receipts/{id}`; others get `404 NOT_FOUND`. If the receipt is visible but extraction hasn't succeeded yet, `404 EXTRACTION_NOT_AVAILABLE` with `details.processing_status` (`PENDING`, `RUNNING`, `RETRY_WAIT` or `FAILED`).
```json
{
  "extraction_id": "uuid",
  "receipt_id": "uuid",
  "status": "NEEDS_REVIEW",
  "merchant": "Acme Bistro",
  "transaction_date": "2026-10-10",
  "total": {"amount": "48.27", "currency": "USD"},
  "tax": {"amount": "3.27", "currency": "USD"},
  "tip": null,
  "receipt_number": "ABC-123",
  "payment_hint": "Visa ****1234",
  "line_items": [{"description": "Pasta", "quantity": "2", "amount": {"amount": "37.00", "currency": "USD"}}],
  "confidence": {"merchant": 0.98, "transaction_date": 0.62, "total": 0.99, "tax": 0.95},
  "issues": [{"code": "LOW_CONFIDENCE", "field": "transaction_date", "details": {"confidence": 0.62, "threshold": 0.85}}],
  "provider": "anthropic",
  "model": "claude-haiku-5-5",
  "prompt_version": "receipt-extraction-v1",
  "validation_config_version": "extraction-validation-v1",
  "created_at": "2026-10-12T06:06:37.532528Z"
}
```
- `status` is `COMPLETE` (no issues) or `NEEDS_REVIEW` (one or more `issues`). Values are reported as extracted, never repaired.
- Amounts are decimal strings with the scale printed on the receipt (`"1280"` for JPY, `"12.50"` for USD). Every amount carries its own currency.
- `confidence` has keys only for fields the model gave a confidence for.
- Issue codes: `MISSING_REQUIRED_FIELD`, `LOW_CONFIDENCE`, `NON_POSITIVE_TOTAL`, `NEGATIVE_AMOUNT`, `CURRENCY_MISMATCH`, `AMOUNTS_EXCEED_TOTAL`, `DATE_IN_FUTURE`, `DATE_IMPLAUSIBLE`.
- Card numbers are masked to the last four digits. Raw provider payloads, token counts and provider request IDs are never returned.

## 5. Processing
### POST `/receipts/{receipt_id}/process`
Explicitly start/retry processing when allowed.

### GET `/processing-jobs/{job_id}` (implemented)
Visible to whoever can see the job's receipt. Jobs are run by the extraction worker (ADR-010). `last_error_code` is one of `AI_PROVIDER_UNAVAILABLE`, `AI_PROVIDER_ERROR`, `AI_OUTPUT_INVALID`, `RECEIPT_NOT_PROCESSABLE`, `RECEIPT_ARTIFACT_MISSING`, `RECEIPT_INTEGRITY_MISMATCH`, `STORAGE_UNAVAILABLE`, `LEASE_EXPIRED` or `INTERNAL_ERROR`. It is set while a job waits to retry (`RETRY_WAIT`) and when it has `FAILED`, and is cleared on success.
```json
{
  "job_id": "uuid",
  "job_type": "RECEIPT_EXTRACTION",
  "status": "RUNNING",
  "attempt_count": 1,
  "last_error_code": null
}
```

## 6. Expense Drafts
### GET `/expense-drafts/{draft_id}`
Returns current draft, validation issues, category recommendation, duplicate candidates, policy results, and decision.

### PATCH `/expense-drafts/{draft_id}`
Employee edits allowed fields.

Example:
```json
{
  "business_purpose": "Customer implementation workshop",
  "category_id": "uuid",
  "project_code": "CLIENT-101"
}
```

Changing material fields invalidates/recomputes policy and decision evidence.

### POST `/expense-drafts/{draft_id}/submit`
Creates/submits an expense claim idempotently.

Response:
```json
{
  "claim_id": "uuid",
  "status": "PENDING_APPROVAL"
}
```

## 7. Claims
### GET `/claims/{claim_id}`
Returns claim plus authorized review evidence.

### GET `/claims`
Filters:
- `status`
- `employee_user_id` (permission restricted)
- `date_from`
- `date_to`
- `category_id`
- pagination

### POST `/claims/{claim_id}/request-info`
Authorized approver/finance requests employee clarification.

## 8. Approvals
### GET `/approvals/inbox`
Returns pending approval requests for current user.

### POST `/approval-requests/{approval_request_id}/approve`
```json
{
  "comment": "Within policy and customer-related."
}
```

### POST `/approval-requests/{approval_request_id}/reject`
```json
{
  "reason_code": "NOT_BUSINESS_RELATED",
  "comment": "Please use personal payment for this item."
}
```

### POST `/approval-requests/{approval_request_id}/request-info`
```json
{
  "question": "Please provide the customer/project name."
}
```

## 9. Policy Administration
Admin only.

### GET `/policy-sets`
### POST `/policy-sets`
### GET `/policy-sets/{id}`
### POST `/policy-sets/{id}/validate`
### POST `/policy-sets/{id}/activate`

Activation must be explicit and audited.

## 10. ERP/Accounting Export
Finance/system role.

### POST `/claims/{claim_id}/export`
Creates or returns an idempotent export job.

### GET `/export-jobs/{job_id}`
Returns export status and safe external reference.

## 11. Audit
### GET `/claims/{claim_id}/audit-events`
Read-only, permission restricted.

Never expose secrets, hidden model chain-of-thought, or raw sensitive provider payloads.

## 12. Future Webhooks
Potential endpoints:
- `/webhooks/erp/{provider}`
- `/webhooks/card-transactions/{provider}`

Requirements:
- Signature validation.
- Replay protection.
- Idempotency.
- Raw body retention only if required and protected.
