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
| 409 | `CATEGORY_CODE_EXISTS` | Category code already used in the organization (`details.category_id`) |
| 409 | `MERCHANT_MAPPING_EXISTS` | Merchant already mapped, after normalization (`details.mapping_id`) |
| 413 | `RECEIPT_TOO_LARGE` | Upload over `MAX_UPLOAD_BYTES` (`details.max_bytes`) |
| 415 | `UNSUPPORTED_RECEIPT_TYPE` | Not JPEG/PNG/PDF by magic bytes, or declared type/extension contradicts contents |
| 422 | `EMPTY_RECEIPT` | Zero-byte upload |
| 422 | `INVALID_CATEGORY` | Category is unknown in the caller's organization, or inactive |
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
  "processing": {"job_id": "uuid", "job_type": "RECEIPT_EXTRACTION", "status": "PENDING", "attempt_count": 0, "last_error_code": null},
  "expense_draft_id": null
}
```
`expense_draft_id` is set once extraction has succeeded; the worker creates the draft in the same transaction (ADR-013).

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
Visible to whoever can see the job's receipt. Jobs are run by the extraction worker (ADR-010). `last_error_code` is one of `AI_PROVIDER_UNAVAILABLE`, `AI_PROVIDER_ERROR`, `AI_OUTPUT_INVALID`, `RECEIPT_NOT_PROCESSABLE`, `RECEIPT_ARTIFACT_MISSING`, `RECEIPT_INTEGRITY_MISMATCH`, `EXPENSE_DRAFT_MISSING`, `STORAGE_UNAVAILABLE`, `LEASE_EXPIRED` or `INTERNAL_ERROR`. Only receipt jobs are reachable here; a draft's categorization job surfaces as `categorization_status` on the draft. It is set while a job waits to retry (`RETRY_WAIT`) and when it has `FAILED`, and is cleared on success.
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
Created by the extraction worker, one per receipt (ADR-013). Visible to whoever can see the receipt; only the owning employee can edit (other same-organization readers get `403 FORBIDDEN`).

### GET `/expense-drafts/{draft_id}` (implemented)
```json
{
  "draft_id": "uuid",
  "receipt_id": "uuid",
  "extraction_id": "uuid",
  "employee_user_id": "uuid",
  "status": "NEEDS_INFO",
  "version": 2,
  "merchant": "Acme Bistro",
  "transaction_date": "2026-10-10",
  "amount": {"amount": "48.27", "currency": "USD"},
  "category_id": "uuid",
  "category_source": "AI",
  "business_purpose": null,
  "project_code": null,
  "client_name": null,
  "field_sources": {"merchant": "EXTRACTION", "transaction_date": "EMPLOYEE", "amount": "EXTRACTION"},
  "issues": [{"code": "MISSING_REQUIRED_FIELD", "field": "business_purpose", "details": {}}],
  "validation_config_version": "expense-draft-validation-v1",
  "category_recommendation": {
    "recommendation_id": "uuid", "source": "AI", "category_id": "uuid", "confidence": 0.93,
    "rationale": "Restaurant receipt with food items.", "applied": true, "draft_version": 1,
    "provider": "anthropic", "model": "claude-haiku-5-5", "prompt_version": "expense-categorization-v1",
    "created_at": "..."
  },
  "categorization_status": "SUCCEEDED",
  "created_at": "...",
  "updated_at": "..."
}
```
- `status` is `READY` when `issues` is empty, else `NEEDS_INFO`. Required: merchant, date, amount, category, business purpose.
- Issue codes: `MISSING_REQUIRED_FIELD`, `NON_POSITIVE_AMOUNT`, `DATE_IN_FUTURE`, `DATE_IMPLAUSIBLE`, plus extraction warnings carried until the employee confirms the field: `LOW_CONFIDENCE`, `CURRENCY_MISMATCH`, `AMOUNTS_EXCEED_TOTAL`, `NEGATIVE_AMOUNT` (`details.extraction_field` names the extracted field; tax and tip map to `amount`).
- `category_source`: `MERCHANT_MAPPING` (deterministic), `AI` (recommendation at confidence ≥ 0.85, applied because the draft had no category), or `EMPLOYEE`. `category_recommendation` is the latest recommendation, applied or not; an unapplied one can be accepted by PATCHing its `category_id`.
- `categorization_status` is the AI categorization job's status, or `null` if none was needed (mapping matched, no categories configured).

### PATCH `/expense-drafts/{draft_id}` (implemented)
Only the fields present change; `null` clears a field. Unknown fields (including `status`, `version`) are `422`.
```json
{
  "business_purpose": "Customer implementation workshop",
  "category_id": "uuid",
  "project_code": "CLIENT-101",
  "transaction_date": "2026-10-10",
  "amount": {"amount": "48.27", "currency": "USD"}
}
```
- Setting merchant, date or amount, even to its current value, marks it `EMPLOYEE` and clears the extraction's warnings for it. Values are still checked (positive amount, plausible date).
- `amount` is a decimal string (max 12 integer digits, 4 decimals) with an ISO-4217 currency; JSON numbers are rejected. Text fields are whitespace-collapsed and card-number-length digit runs are masked.
- `category_id` must be an active category of the caller's organization (`422 INVALID_CATEGORY`). Setting it makes the category `EMPLOYEE`-sourced: the system never replaces it.
- Changing the merchant re-runs categorization unless the employee chose the category: a matching mapping applies immediately; otherwise the AI job is re-armed and any AI or mapping category is cleared.
- Every effective change increments `version` and writes an immutable revision; an identical retry changes nothing and returns the current draft.

### POST `/expense-drafts/{draft_id}/submit`
Creates/submits an expense claim idempotently.

Response:
```json
{
  "claim_id": "uuid",
  "status": "PENDING_APPROVAL"
}
```

## 6a. Expense Categories (implemented)
Organization configuration (ADR-013). Writes require `ADMIN` (others: `403`).

### GET `/expense-categories`
Every authenticated member of the organization. All categories ordered by code, including inactive ones (`active: false`), since drafts may refer to them.
```json
[{"category_id": "uuid", "code": "MEALS", "name": "Meals", "description": "Restaurants and cafes", "active": true, "created_at": "...", "updated_at": "..."}]
```

### POST `/expense-categories`
`{"code": "MEALS", "name": "Meals", "description": "Restaurants and cafes"}` → `201`. `code` matches `^[A-Z][A-Z0-9_]{1,31}$` and is immutable; `description` is shown to the AI classifier. Duplicate code: `409 CATEGORY_CODE_EXISTS`.

### PATCH `/expense-categories/{category_id}`
Any of `name`, `description` (nullable), `active`. Deactivate instead of deleting. Other organizations' IDs: `404`.

### GET `/merchant-category-mappings`
`ADMIN`, `FINANCE`, `AUDITOR`. `[{"mapping_id", "merchant_key", "category_id", "created_at"}]`.

### POST `/merchant-category-mappings`
`{"merchant": "Acme Bistro, Inc.", "category_id": "uuid"}` → `201` with `merchant_key: "acme bistro inc"`. Matching is exact on the normalized key (case, punctuation and spacing ignored; no fuzzy matching). Same key again: `409 MERCHANT_MAPPING_EXISTS`. Inactive or unknown category: `422 INVALID_CATEGORY`.

### DELETE `/merchant-category-mappings/{mapping_id}`
`204`. Drafts that already used the mapping keep their category.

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
