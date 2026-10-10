# Initial REST API Specification

Base path: `/api/v1`

This is a design contract, not yet generated code. FastAPI OpenAPI becomes the executable specification once implemented.

## 1. Conventions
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

## 3. Health
### GET `/health`
Returns process health.

### GET `/ready`
Returns dependency readiness appropriate for deployment checks.

## 4. Receipts
### POST `/receipts`
Multipart upload.

Response `202 Accepted`:
```json
{
  "receipt_id": "uuid",
  "processing_job_id": "uuid",
  "status": "PENDING"
}
```

### GET `/receipts/{receipt_id}`
Returns receipt metadata and authorized processing status.

### GET `/receipts/{receipt_id}/extraction`
Returns latest structured extraction and confidence, excluding raw sensitive provider payload.

## 5. Processing
### POST `/receipts/{receipt_id}/process`
Explicitly start/retry processing when allowed.

### GET `/processing-jobs/{job_id}`
```json
{
  "job_id": "uuid",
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
