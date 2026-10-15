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
| 401 | `AUTHENTICATION_REQUIRED` | No valid session cookie or bearer token |
| 401 | `INVALID_CREDENTIALS` | Wrong email or password, unknown email, or account locked or not active (one answer for all) |
| 403 | `CSRF_HEADER_REQUIRED` | Cookie-authenticated write, or a sign-in POST, without `X-CSRF-Protection: 1` |
| 409 | `USER_EXISTS` | Inviting an email that already has an account |
| 409 | `LAST_ADMIN` | The change would leave no active admin, or remove the caller's own admin rights |
| 410 | `LINK_INVALID` | Invitation or reset link unknown, used, replaced or expired |
| 403 | `FORBIDDEN` | Role can never perform the action |
| 404 | `NOT_FOUND` | Missing **or** not authorized |
| 409 | `DRAFT_LOCKED` | The expense's report is pending or decided (`details.claim_id`, `details.claim_status`) |
| 409 | `REPORT_LOCKED` | Report is pending or decided (`details.claim_id`, `details.claim_status`) |
| 409 | `DRAFT_IN_ANOTHER_REPORT` | Expense already belongs to another report (`details.claim_id`) |
| 409 | `EXPORT_NOT_CONFIGURED` | `EXPORT_ADAPTER=none`: this deployment doesn't export |
| 409 | `INVALID_STATE_TRANSITION` | Approval step no longer pending, or the claim can't make that move (`details.status`) |
| 404 | `ASSESSMENT_NOT_AVAILABLE` | Draft is visible to the caller but has never been assessed |
| 404 | `EXTRACTION_NOT_AVAILABLE` | Receipt is visible to the caller but has no extraction yet (`details.processing_status`) |
| 409 | `IDEMPOTENCY_KEY_REUSED` | Same `Idempotency-Key`, different request body |
| 409 | `CATEGORY_CODE_EXISTS` | Category code already used in the organization (`details.category_id`) |
| 409 | `MERCHANT_MAPPING_EXISTS` | Merchant already mapped, after normalization (`details.mapping_id`) |
| 413 | `RECEIPT_TOO_LARGE` | Upload over `MAX_UPLOAD_BYTES` (`details.max_bytes`) |
| 415 | `UNSUPPORTED_RECEIPT_TYPE` | Not JPEG/PNG/PDF by magic bytes, or declared type/extension contradicts contents |
| 422 | `EMPTY_RECEIPT` | Zero-byte upload |
| 422 | `INVALID_CATEGORY` | Category is unknown in the caller's organization, or inactive |
| 422 | `DRAFT_NOT_READY` | Submitting a report with an expense that isn't `READY` (`details.draft_ids`) |
| 422 | `REPORT_EMPTY` | Submitting a report with no expenses |
| 422 | `REIMBURSEMENT_REQUIRED` | Submitting a report with no reimbursement method |
| 422 | `REPORT_CURRENCY_MIXED` | A report's expenses use more than one currency (`details.currencies`) |
| 422 | `APPROVER_NOT_CONFIGURED` | No approver is assigned to the employee |
| 422 | `POLICY_SET_INVALID` | Policy set can't be activated (`details.errors`, e.g. `UNKNOWN_CATEGORY`) |
| 422 | `VALIDATION_ERROR` | Malformed request (missing field, bad UUID, bad header) |
| 503 | `STORAGE_UNAVAILABLE` | Object storage write failed; nothing was persisted |

## 3. Health
### GET `/health` (implemented)
Process liveness. Never touches dependencies. `200 {"status": "ok"}`.

### GET `/ready` (implemented)
`200 {"status": "ready", "checks": {"database": "ok", "storage": "ok"}}`, or `503` with `"not_ready"` and the failing check marked `"error"`. Bounded by `DATABASE_CONNECT_TIMEOUT_SECONDS` and, for S3 storage, `S3_TIMEOUT_SECONDS`. The storage check is a writable root (local files) or `HeadBucket` (S3, ADR-022).

## 3a. Sign-in and session (implemented, ADR-020)
Browsers authenticate with an HttpOnly session cookie set by the endpoints below. Development and tests may send `Authorization: Bearer <DEV_AUTH_TOKENS token>` instead (ADR-007; refused in production). A request with a bearer token is judged on it alone. Cookie-authenticated `POST`/`PUT`/`PATCH`/`DELETE` requests, and every `POST /auth/...`, need the header `X-CSRF-Protection: 1` (`403 CSRF_HEADER_REQUIRED`). Sign-in responses send `Cache-Control: no-store`.

### GET `/me`
```json
{"user_id": "uuid", "organization_id": "uuid", "organization_name": "Acme", "roles": ["EMPLOYEE"],
 "email": "pat@acme.com", "display_name": "Pat", "has_password": true, "identities": ["google"],
 "auth": "SESSION"}
```
For the UI to decide what to show; every endpoint still authorizes on its own (ADR-018). With a development token, `email`, `display_name` and `organization_name` are null and `auth` is `DEV_TOKEN`.

### GET `/auth/config` (public)
`{"password": true, "providers": [{"name": "google", "label": "Google", "accepts_invitations": true}], "dev_tokens": false}`. `accepts_invitations`: the provider is trusted to verify emails, so a verified email matching an invitation (or an existing account) signs in; other providers must be linked first.

### POST `/auth/login`
`{"email", "password"}` → `200` with the `/me` body and the session cookie. Any failure is `401 INVALID_CREDENTIALS` with the same message. Five wrong passwords lock the account for 15 minutes.

### POST `/auth/logout`
Ends the session and clears the cookie. `204`, also when not signed in.

### POST `/auth/links/inspect`
`{"token"}` → `{"purpose": "INVITE" | "PASSWORD_RESET", "email", "display_name", "organization_name", "expires_at"}`, or `410 LINK_INVALID`. The token comes from the link's fragment (`/invite#<token>`, `/reset#<token>`) and travels only in request bodies.

### POST `/auth/links/complete`
`{"token", "password"}` → sets the password (12–128 characters; `422 VALIDATION_ERROR` with `details.field: "password"`), activates an invited user, ends every other session and open link, and signs in: `200` with the `/me` body and the cookie.

### POST `/auth/password`
Signed-in users: `{"current_password", "new_password"}` → `204`. Wrong current password: `401 INVALID_CREDENTIALS`. Ends the user's other sessions.

### GET `/auth/oidc/{provider}/start?intent=login|link`
Redirects (`302`) to the provider with PKCE, `state` and `nonce`, and sets a short-lived state cookie. `intent=link` needs a session and adds the provider account to it. Unknown provider: `404`.

### GET `/auth/oidc/{provider}/callback?code&state`
The provider's redirect target (register `{PUBLIC_BASE_URL}/api/v1/auth/oidc/{provider}/callback`). On success it sets the session cookie and redirects to `/` (for `link`, to `/account?linked={provider}`). Otherwise it redirects to `/login?error=CODE` (`/account?error=CODE` when linking, for errors other than `STATE_MISMATCH`): `STATE_MISMATCH`, `CANCELLED`, `PROVIDER_ERROR`, `PROVIDER_UNAVAILABLE`, `NO_ACCOUNT`, `EMAIL_NOT_VERIFIED`, `ACCOUNT_DISABLED`, `IDENTITY_IN_USE`, `ALREADY_LINKED`, `SIGN_IN_REQUIRED`, `RETRY`.

## 3b. Users (implemented, ADR-020)
Read: `ADMIN`, `FINANCE`, `AUDITOR`; write: `ADMIN`. Other organizations' users are `404`. Responses that contain a link send `Cache-Control: no-store`; the link is shown once (only its digest is stored).

User shape: `{"user_id", "email", "display_name", "roles", "status": "INVITED" | "ACTIVE" | "DISABLED", "has_password", "identities": ["google"], "last_sign_in_at", "created_at"}`.

### GET `/users`
The organization's users, by name.

### POST `/users`
`{"email", "display_name", "roles": ["EMPLOYEE", ...]}` → `201 {"user": {...}, "link": {"purpose": "INVITE", "url": "https://.../invite#<token>", "expires_at"}}`. Existing email: `409 USER_EXISTS`.

### PATCH `/users/{user_id}`
Any of `display_name`, `roles` (at least one), `enabled` (`false` disables and ends the user's sessions and links at once; `true` re-enables: `ACTIVE`, or `INVITED` if they never set up a sign-in). Removing your own admin role, disabling yourself, or leaving the organization without an active admin: `409 LAST_ADMIN`.

### POST `/users/{user_id}/invitation`
A new invitation link for an `INVITED` user (the old one stops working). Others: `409 INVALID_STATE_TRANSITION`.

### POST `/users/{user_id}/password-reset`
A one-time reset link for an `ACTIVE` user (24 hours). Using it sets a new password and signs out the user's sessions.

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

### GET `/receipts/{receipt_id}/content` (implemented)
The stored file with its own content type (`image/jpeg`, `image/png`, `application/pdf`). Verified against the receipt's SHA-256 before serving; a mismatch is `503 STORAGE_UNAVAILABLE` and the bytes are never sent. Headers: `Content-Disposition: inline; filename="receipt-{id}.{ext}"`, `X-Content-Type-Options: nosniff`, `Cache-Control: private, no-store`, `Content-Security-Policy: sandbox; default-src 'none'; img-src 'self'`. Same visibility as the receipt.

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
Created by the extraction worker, one per receipt (ADR-013). Visible to whoever can see the receipt; only the owning employee can edit (other same-organization readers get `403 FORBIDDEN`). Receipts, their files and extractions, drafts and draft assessments are also readable by anyone an approval step of the draft's claim was ever assigned to (ADR-018).

### GET `/expense-drafts` (implemented)
Newest first; `limit` (1–100, default 50), `offset`. Employees see their own drafts; `FINANCE`, `ADMIN` and `AUDITOR` see the organization's and may filter with `employee_user_id` (others get `403` for anyone but themselves). Items have the same shape as below.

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

### POST `/expense-drafts/{draft_id}/assessments` (implemented)
Evaluates the draft's current version against the organization's active policy set, checks it for duplicates and records the decision (ADR-014). Synchronous, deterministic, no model call; `201` with the assessment below. Every call appends a new immutable assessment. Allowed for the owning employee, `FINANCE` and `ADMIN`; other same-organization readers (e.g. `AUDITOR`) get `403`, everyone else `404`.

### GET `/expense-drafts/{draft_id}/assessment` (implemented)
The latest assessment; visible to whoever can see the draft. `404 ASSESSMENT_NOT_AVAILABLE` if the draft was never assessed.
```json
{
  "assessment_id": "uuid",
  "draft_id": "uuid",
  "draft_version": 3,
  "stale": false,
  "decision": "REVIEW",
  "reason_codes": ["APPROVAL_REQUIRED", "POSSIBLE_DUPLICATE"],
  "required_approvals": ["MANAGER"],
  "policy": {
    "policy_set_id": "uuid", "name": "Default", "version": 2, "status": "WARN",
    "results": [
      {"rule_id": "uuid", "rule_code": "meal-max-001", "rule_type": "CATEGORY_AMOUNT_LIMIT",
       "result": "WARN", "reason_code": "OVER_LIMIT", "approval_level": "MANAGER",
       "message": "92.10 USD is over the MEALS limit of 75.00 USD.",
       "evidence": {"category_code": "MEALS", "amount": "92.10", "currency": "USD", "limit": "75.00"}}
    ]
  },
  "duplicates": [
    {"candidate_draft_id": "uuid", "strength": "HIGH", "day_difference": 0,
     "signals": ["SAME_RECEIPT_NUMBER", "SAME_EMPLOYEE", "SAME_MERCHANT", "SAME_AMOUNT", "SAME_DATE"]}
  ],
  "evaluation_date": "2026-10-13",
  "decision_config_version": "decision-v1",
  "duplicate_config_version": "duplicate-detection-v1",
  "created_at": "..."
}
```
- `decision`: `REJECT_RECOMMENDATION` on any `FAIL` (`POLICY_FAIL`) or the same receipt file on an earlier draft (`DUPLICATE_RECEIPT`). Else `REVIEW` with any of `DRAFT_INCOMPLETE`, `NO_ACTIVE_POLICY`, `POLICY_WARN`, `APPROVAL_REQUIRED`, `POSSIBLE_DUPLICATE`, `CATEGORY_UNCONFIRMED` (AI-chosen category nobody confirmed), `CATEGORY_INACTIVE`. Else `AUTO_PROCESS`. All applicable reasons are listed. A recommendation only: it never approves or pays anything.
- `policy` is `null` when no set was active. Rule `reason_code`s include `INPUT_MISSING` and `CURRENCY_NOT_COVERED`, both `WARN`.
- `duplicates`: earlier drafts in the organization, strongest first, at most 10. `candidate_draft_id` is `null` when the caller can't see the other draft.
- `stale` is true when the draft's version or the active policy set changed since; assess again.

Expenses are submitted as part of an expense report (§7, ADR-019); there is no per-draft submit. A draft whose report is pending or decided can't be edited (`409 DRAFT_LOCKED`). Draft responses include `claim_id` and `claim_status` of the report it's in.

## 6a. Expense Categories (implemented)
Organization configuration (ADR-013). Writes require `ADMIN` (others: `403`).

### GET `/expense-categories`
Every authenticated member of the organization. All categories ordered by code (`OTHER`, the catch-all, last), including inactive ones (`active: false`), since drafts may refer to them.
```json
[{"category_id": "uuid", "code": "MEALS", "name": "Meals", "description": "Restaurants and cafes", "active": true, "created_at": "...", "updated_at": "..."}]
```

### POST `/expense-categories`
`{"code": "MEALS", "name": "Meals", "description": "Restaurants and cafes"}` → `201`. `code` matches `^[A-Z][A-Z0-9_]{1,31}$` and is immutable; `description` is shown to the AI classifier. Duplicate code: `409 CATEGORY_CODE_EXISTS`.

### PATCH `/expense-categories/{category_id}`
Any of `name`, `description` (nullable), `active`, `external_mapping`. Deactivate instead of deleting. Other organizations' IDs: `404`.
- `external_mapping` replaces the category's accounting mapping (`{}` clears it): up to 5 adapter sections of up to 10 string values, keys `^[a-z][a-z0-9_]{0,63}$`. Used by export adapters (ADR-017): `{"quickbooks": {"expense_account_id": "13"}, "erpnext": {"expense_account": "Meals - ED", "cost_center": "Main - ED"}}`. Categories in responses include `external_mapping`.

### GET `/merchant-category-mappings`
`ADMIN`, `FINANCE`, `AUDITOR`. `[{"mapping_id", "merchant_key", "category_id", "created_at"}]`.

### POST `/merchant-category-mappings`
`{"merchant": "Acme Bistro, Inc.", "category_id": "uuid"}` → `201` with `merchant_key: "acme bistro inc"`. Matching is exact on the normalized key (case, punctuation and spacing ignored; no fuzzy matching). Same key again: `409 MERCHANT_MAPPING_EXISTS`. Inactive or unknown category: `422 INVALID_CATEGORY`.

### DELETE `/merchant-category-mappings/{mapping_id}`
`204`. Drafts that already used the mapping keep their category.

## 7. Expense Reports (claims, implemented)
An expense report (the API's "claim") holds one or more expenses (drafts, each with its receipt) and how the employee is reimbursed. It is assembled as `DRAFT`, then submitted, approved and exported as a whole (ADR-015, ADR-019). Visible to the owner, `FINANCE`, `ADMIN`, `AUDITOR`, and anyone an approval step of it was ever assigned to; others get `404`.

### POST `/claims`
`EMPLOYEE` only. `{"title": "October trip", "reimbursement": {...}}` (reimbursement optional) → `201` with the report in `DRAFT`.

Reimbursement body:
```json
{"method": "ZELLE", "zelle_account": "alex@example.com"}
```
```json
{"method": "CHECK", "check_payable_to": "Alex Example",
 "mailing_address": {"line1": "1 Main St", "line2": "Apt 2", "city": "Springfield", "state": "IL", "postal_code": "62701"}}
```
Zelle takes an email or a US mobile number (stored lower-cased or as `+1XXXXXXXXXX`). Checks need the payee, a street, city, two-letter US state and a ZIP or ZIP+4. A bad value is `422 VALIDATION_ERROR` with `details.field` naming it; the value is never echoed.

### PATCH `/claims/{claim_id}`
Owner, in `DRAFT` or `NEEDS_INFO` (otherwise `409 REPORT_LOCKED`). `title` and/or `reimbursement` (`null` clears it; a new method replaces the old method's details).

### DELETE `/claims/{claim_id}`
Owner, `DRAFT` only (never submitted). `204`; its expenses become unassigned.

### POST `/claims/{claim_id}/items` and DELETE `/claims/{claim_id}/items/{draft_id}`
Owner, in `DRAFT` or `NEEDS_INFO`. Add `{"draft_id": "uuid"}` (one of the owner's drafts; adding it again is a no-op; a draft in another report is `409 DRAFT_IN_ANOTHER_REPORT` with `details.claim_id`) or remove an expense. Both return the report.

### POST `/claims/{claim_id}/submit`
Owner. Requires at least one expense (`422 REPORT_EMPTY`), every expense `READY` (`422 DRAFT_NOT_READY`, `details.draft_ids`), a reimbursement method (`422 REIMBURSEMENT_REQUIRED`), one currency across the expenses (`422 REPORT_CURRENCY_MIXED`, `details.currencies`), and an approver assigned to the employee (`422 APPROVER_NOT_CONFIGURED`). Assesses every expense again, copies their values onto the items, takes the strictest decision and the union of required approvals, and opens the first approval step: `201`. Idempotent: a pending or decided report is returned unchanged (`200`). From `NEEDS_INFO` it resubmits (`submission_number` + 1).

### GET `/claims/{claim_id}`
```json
{
  "claim_id": "uuid", "employee_user_id": "uuid", "title": "October trip",
  "status": "PENDING_APPROVAL", "submission_number": 1,
  "reimbursement": {"method": "ZELLE", "zelle_account": "alex@example.com", "check_payable_to": null,
                    "check_address": null, "details_visible": true},
  "total": {"amount": "69.77", "currency": "USD"}, "item_count": 2,
  "decision": "REVIEW", "approval_plan": ["MANAGER"], "routing_config_version": "approval-routing-v1",
  "items": [
    {"draft_id": "uuid", "receipt_id": "uuid", "position": 0, "merchant": "Acme Bistro",
     "transaction_date": "2026-10-10", "amount": {"amount": "48.27", "currency": "USD"},
     "category_id": "uuid", "business_purpose": "Client lunch", "project_code": null, "client_name": null,
     "draft_status": "READY", "decision": "REVIEW", "reason_codes": ["POLICY_WARN"], "assessment_id": "uuid"}
  ],
  "approvals": [{"approval_request_id": "uuid", "submission_number": 1, "sequence": 1, "level": "MANAGER",
                 "approver_user_id": "uuid", "approver_role": null, "status": "PENDING", "actions": [], "...": "..."}],
  "export": null,
  "submitted_at": "...", "decided_at": null, "created_at": "...", "updated_at": "..."
}
```
- `status`: `DRAFT`, `PENDING_APPROVAL`, `NEEDS_INFO` (an approver asked a question; edit and resubmit), `APPROVED`, `REJECTED` (final), then `EXPORT_PENDING`, `EXPORTED` or `EXPORT_FAILED` (§10).
- `reimbursement`: for approvers and auditors, `details_visible` is `false` and only `method` is set.
- `items` show the drafts' current values while the report is editable, and the submitted copies afterwards. `decision` is the strictest of the items' decisions.
- `approvals` lists every step of every submission; `CANCELLED` steps were moved to a new approver. `approvals` and `export` are single-report reads only.

### GET `/claims/{claim_id}/items/{draft_id}/assessment`
The assessment of one expense in the latest submission (same shape as §6 `GET .../assessment`), or that expense's latest assessment while the report is being assembled. For everyone who can see the report: this is how approvers see policy and duplicate evidence.

### GET `/claims`
Query: `status`, `employee_user_id` (org-wide readers only; others get `403` for anyone but themselves), `limit` (1–100, default 50), `offset`. Newest first. Employees see their own reports; `FINANCE`/`ADMIN`/`AUDITOR` see the organization's.

Request-info is an approval action (§8).

## 8. Approvals (implemented)
Authority comes from the step's assignment and the caller's role, never from the body: a `MANAGER` step needs the assigned user with role `APPROVER`, a `FINANCE` step needs role `FINANCE`. Nobody acts on their own claim, and one person can't approve two steps of one submission. Callers who can see the claim but lack authority get `403`; others get `404`. Each action returns the claim (§7). Repeating the action that closed a step returns the claim unchanged (`200`); any other action on a closed step is `409 INVALID_STATE_TRANSITION` (`details.status`). Comments and questions are whitespace-collapsed and card-number-length digit runs are masked. ADR-015.

### GET `/approvals/inbox`
Pending steps for the caller: assigned to them (with `APPROVER`) or to the `FINANCE` pool (with `FINANCE`), never their own reports. Oldest first, `limit` ≤ 100.
```json
[{"approval_request_id": "uuid", "claim_id": "uuid", "level": "MANAGER", "submission_number": 1, "sequence": 1,
  "requested_at": "...", "employee_user_id": "uuid", "title": "October trip",
  "total": {"amount": "69.77", "currency": "USD"}, "item_count": 2, "decision": "REVIEW"}]
```

### POST `/approval-requests/{approval_request_id}/approve`
```json
{
  "comment": "Within policy and customer-related."
}
```

`comment` optional (≤ 1000 chars). Opens the next step, or approves the claim after the last one.

### POST `/approval-requests/{approval_request_id}/reject`
```json
{
  "reason_code": "NOT_BUSINESS_RELATED",
  "comment": "Please use personal payment for this item."
}
```

`reason_code` required: `NOT_BUSINESS_RELATED`, `POLICY_VIOLATION`, `DUPLICATE`, `INSUFFICIENT_DOCUMENTATION`, `OTHER`. The claim becomes `REJECTED` (final).

### POST `/approval-requests/{approval_request_id}/request-info`
```json
{
  "question": "Please provide the customer/project name."
}
```

The claim becomes `NEEDS_INFO` and the draft editable; the employee resubmits.

## 8a. Approver Assignments (implemented)
Who approves each employee's claims. Writes `ADMIN` only; `ADMIN`, `FINANCE`, `AUDITOR` read.

### GET `/approver-assignments`
`[{"employee_user_id", "approver_user_id", "updated_by_user_id", "created_at", "updated_at", "reassigned_request_count": 0}]`

### PUT `/approver-assignments/{employee_user_id}`
`{"approver_user_id": "uuid"}`. Creates or changes the assignment; the employee's open manager steps move to the new approver (`reassigned_request_count`). Self-assignment is `422`.

### DELETE `/approver-assignments/{employee_user_id}`
`204`. Open steps stay with their approver; the employee can't submit until a new assignment exists.

## 9. Policy Administration (implemented)
Writes, validation and activation require `ADMIN`; `ADMIN`, `FINANCE` and `AUDITOR` can read (others: `403`). Other organizations' sets are `404`. ADR-014.

### GET `/policy-sets`
Summaries (no `rules`), by name then newest version.

### POST `/policy-sets`
Creates the next version of `name` as `DRAFT` (`201`). Sets are immutable: change policy by creating a new version.
```json
{
  "name": "Default",
  "description": "Company expense policy",
  "rules": [
    {"rule_type": "CATEGORY_AMOUNT_LIMIT", "rule_code": "meal-max-001", "category_codes": ["MEALS"],
     "limits": {"USD": "75.00", "EUR": "70.00"}, "outcome": "WARN", "approval_level": "MANAGER"},
    {"rule_type": "DISALLOWED_CATEGORY", "rule_code": "no-gifts", "category_codes": ["GIFTS"]},
    {"rule_type": "EXPENSE_AGE_LIMIT", "rule_code": "age-90", "max_age_days": 90, "outcome": "FAIL"},
    {"rule_type": "WEEKEND_OR_HOLIDAY", "rule_code": "weekend", "weekend_days": [6, 7], "holidays": ["2026-12-25"]},
    {"rule_type": "APPROVAL_THRESHOLD", "rule_code": "finance-1000", "approval_level": "FINANCE", "limits": {"USD": "1000.00"}}
  ]
}
```
- 1–100 rules with unique `rule_code`s (`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`). Unknown keys or rule types are `422`.
- Amounts are decimal strings (≤ 12 integer digits, ≤ 4 decimals) keyed by ISO-4217 currency. Limits are inclusive: only an amount strictly above triggers. An amount in a currency the rule has no limit for gives `WARN CURRENCY_NOT_COVERED` (no conversion).
- `outcome` is `WARN` or `FAIL` where the rule type allows it; `WEEKEND_OR_HOLIDAY` only warns, `DISALLOWED_CATEGORY` always fails. `approval_level` is `MANAGER` or `FINANCE`. `weekend_days` are ISO weekdays (Monday 1 … Sunday 7). `APPROVAL_THRESHOLD` applies to all categories unless `category_codes` is given.

### GET `/policy-sets/{id}`
The set with `rules[]` (`rule_id`, `position`, `rule_code`, `rule_type`, `configuration`).

### POST `/policy-sets/{id}/validate`
`{"valid": false, "errors": [{"rule_code": "meal-max-001", "code": "UNKNOWN_CATEGORY", "message": "..."}]}`. Changes nothing.

### POST `/policy-sets/{id}/activate`
Makes the set `ACTIVE` and retires the previously active one, in one audited transaction. Activating the active set is a no-op; a `RETIRED` set can be re-activated. `422 POLICY_SET_INVALID` (with `details.errors` as above) when validation fails.

## 10. ERP/Accounting Export (implemented)
ADR-016, ADR-017. With `EXPORT_ADAPTER` set to `mock` (development), `quickbooks` or `erpnext`, final approval queues the export automatically and the worker sends it; the real adapters post a journal entry (debit the category's mapped expense account, credit the configured liability) and `external_reference` is `JournalEntry:<Id>` (QuickBooks) or the entry name, e.g. `ACC-JV-2026-00001` (ERPNext). With `EXPORT_ADAPTER=none`, approved claims stay `APPROVED`.

### POST `/claims/{claim_id}/export`
`FINANCE` or `ADMIN` (others who can see the claim: `403`). Queues an `APPROVED` claim or retries an `EXPORT_FAILED` one: `202` with the job, claim → `EXPORT_PENDING`. A pending or exported claim returns its job unchanged (`200`). Other states: `409 INVALID_STATE_TRANSITION`. No adapter configured: `409 EXPORT_NOT_CONFIGURED`.
```json
{
  "export_job_id": "uuid", "claim_id": "uuid", "adapter_type": "mock",
  "status": "SUCCEEDED", "attempt_count": 1,
  "external_reference": "MOCK-1A2B3C4D5E6F7A8B", "last_error_code": null,
  "completed_at": "...", "created_at": "...", "updated_at": "..."
}
```
- `status`: `PENDING`, `RUNNING`, `RETRY_WAIT`, `SUCCEEDED`, `FAILED`. Every attempt sends the idempotency key `expense-claim:{claim_id}`, so a retry never creates a second entry in the target.
- `last_error_code`: `EXPORT_UNAVAILABLE` (retried), `EXPORT_REJECTED` or an adapter's own code, `LEASE_EXPIRED`, `INTERNAL_ERROR`. Adapter codes: retried `QBO_TIMEOUT`, `QBO_UNREACHABLE`, `QBO_HTTP_429`/`5xx`, `ERPNEXT_TIMEOUT`, `ERPNEXT_UNREACHABLE`, `ERPNEXT_HTTP_429`/`5xx`; not retried `*_ACCOUNT_NOT_MAPPED`, `*_CURRENCY_MISMATCH`, `*_AUTH_FAILED`, `QBO_AMOUNT_PRECISION`, `QBO_FAULT_<code>`, `ERPNEXT_HTTP_417`.

### GET `/export-jobs/{job_id}`
`FINANCE`, `ADMIN`, `AUDITOR`; everyone else `404`. Same shape as above. The claim's latest export also shows as `export` on `GET /claims/{id}` (`export_job_id`, `adapter_type`, `status`, `external_reference`, `last_error_code`).

## 11. Audit
### GET `/claims/{claim_id}/audit-events` (implemented)
`FINANCE`, `ADMIN`, `AUDITOR` (others who can see the claim: `403`). The claim's, its draft's and its receipt's events, oldest first: `[{"event_id", "action", "actor_type", "actor_id", "entity_type", "entity_id", "request_id", "metadata", "created_at"}]`. Metadata holds IDs, versions and codes only.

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
