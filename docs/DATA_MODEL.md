# Data Model

## 1. Modeling Rules
- Use UUIDs for externally visible identifiers.
- Include `organization_id` on tenant-owned entities.
- Use UTC timestamps.
- Use `Decimal`/database `NUMERIC` for money.
- Store currency as ISO-4217 code.
- Prefer append-only records for audit evidence and approval actions.
- Soft deletion/retention strategy must be explicit for financial records.
- Identifiers longer than 63 characters are truncated by PostgreSQL, so constraint and index names must stay under that.

**Implementation status (Phase 1):** `receipts`, `processing_jobs` and `audit_events` exist (migration `0002`). `organization_id` and user ID columns are plain UUIDs, not foreign keys, because `organizations` and `users` tables don't exist yet. Identities come from the auth stub (ADR-007). Add the FKs when those tables are introduced.

## 2. Core Entities

### Organization
- `id`
- `name`
- `default_currency`
- `created_at`

### User
- `id`
- `organization_id`
- `external_subject_id`
- `email`
- `display_name`
- `status`

### EmployeeProfile
- `id`
- `organization_id`
- `user_id`
- `employee_number`
- `department`
- `manager_user_id`
- `cost_center`
- `active`

### Receipt
- `id`
- `organization_id`
- `owner_user_id`
- `object_key`
- `content_type`
- `size_bytes`
- `sha256` (lowercase hex; check constraint)
- `upload_status` (`STORED`; `PENDING_SCAN` expected with malware scanning)
- `idempotency_key` (nullable; client `Idempotency-Key`)
- `created_at`

Indexes:
- `(organization_id, sha256)`
- `(organization_id, owner_user_id, created_at)`

Unique:
- `object_key`
- `(organization_id, owner_user_id, idempotency_key)`. NULLs are distinct, so uploads without a key never collide. This constraint is what makes concurrent retries safe.

`object_key` is `organizations/{organization_id}/receipts/{receipt_id}`, generated server-side and never derived from the client filename. The original filename isn't stored, since it can contain personal data.

### ReceiptExtraction
- `id`
- `receipt_id`
- `provider`
- `model`
- `prompt_version`
- `merchant`
- `transaction_date`
- `total_amount`
- `currency`
- `tax_amount`
- `tip_amount`
- `receipt_number`
- `payment_hint_redacted`
- `line_items_json`
- `confidence_json`
- `raw_structured_output_json` (sanitized, schema-validated)
- `created_at`

Never persist hidden chain-of-thought.

### ExpenseCategory
- `id`
- `organization_id`
- `code`
- `name`
- `active`
- `external_mapping_json`

### ExpenseDraft
- `id`
- `organization_id`
- `employee_user_id`
- `receipt_id`
- `merchant`
- `transaction_date`
- `amount`
- `currency`
- `category_id`
- `business_purpose`
- `project_code`
- `client_name`
- `source_version`
- `created_at`
- `updated_at`

### DuplicateCandidate
- `id`
- `organization_id`
- `draft_id`
- `candidate_claim_id`
- `score`
- `signals_json`
- `status` (`POSSIBLE`, `CONFIRMED`, `DISMISSED`)
- `created_at`

### PolicySet
- `id`
- `organization_id`
- `name`
- `version`
- `status` (`DRAFT`, `ACTIVE`, `RETIRED`)
- `effective_from`
- `created_at`

Unique:
- `(organization_id, name, version)`

### PolicyRule
- `id`
- `policy_set_id`
- `rule_code`
- `rule_type`
- `priority`
- `configuration_json`
- `active`

### PolicyEvaluation
- `id`
- `organization_id`
- `draft_id` or `claim_id`
- `policy_set_id`
- `overall_status`
- `evaluated_at`

### PolicyRuleResult
- `id`
- `policy_evaluation_id`
- `policy_rule_id`
- `result` (`PASS`, `WARN`, `FAIL`)
- `message`
- `evidence_json`

### ExpenseDecision
- `id`
- `organization_id`
- `draft_id`
- `decision` (`AUTO_PROCESS`, `REVIEW`, `REJECT_RECOMMENDATION`)
- `reason_codes_json`
- `explanation`
- `configuration_version`
- `created_at`

### ExpenseClaim
- `id`
- `organization_id`
- `employee_user_id`
- `receipt_id`
- `category_id`
- `merchant`
- `transaction_date`
- `amount`
- `currency`
- `business_purpose`
- `status`
- `policy_set_id`
- `decision_id`
- `created_at`
- `updated_at`

### ApprovalRequest
- `id`
- `organization_id`
- `claim_id`
- `approver_user_id`
- `sequence`
- `status` (`PENDING`, `APPROVED`, `REJECTED`, `INFO_REQUESTED`, `CANCELLED`)
- `created_at`
- `completed_at`

### ApprovalAction
- `id`
- `approval_request_id`
- `actor_user_id`
- `action`
- `comment`
- `created_at`

### ExportJob
- `id`
- `organization_id`
- `claim_id`
- `adapter_type`
- `idempotency_key`
- `status`
- `attempt_count`
- `external_reference`
- `last_error_code`
- `created_at`
- `updated_at`

Unique:
- `(organization_id, adapter_type, idempotency_key)`

### AuditEvent
- `id`
- `organization_id`
- `actor_type` (`USER`, `SYSTEM`, `AI`, `INTEGRATION`)
- `actor_id`
- `action`
- `entity_type`
- `entity_id`
- `request_id`
- `metadata_json` (sanitized)
- `created_at`

Audit events are append-only. The repository exposes no update or delete, and a `BEFORE UPDATE OR DELETE` trigger (`audit_events_append_only`) rejects mutations in the database itself. `TRUNCATE` is not covered by row triggers; the production application role must not own the table.

Index: `(organization_id, entity_type, entity_id, created_at)`.

Actions in use: `RECEIPT_UPLOADED`. Its metadata holds `content_type`, `size_bytes`, `sha256`, `processing_job_id`, `idempotency_key_supplied` and `exact_duplicate_of[]`, and never the filename or file contents.

### ProcessingJob
- `id`
- `organization_id`
- `job_type`
- `entity_id`
- `status` (`PENDING`, `RUNNING`, `SUCCEEDED`, `FAILED`, `RETRY_WAIT`)
- `attempt_count`
- `available_at`
- `locked_at`
- `last_error_code`
- `created_at`
- `updated_at`

Unique:
- `(organization_id, job_type, entity_id)`. One job per entity and type; retries reuse it and increment `attempt_count`.

Index: `(status, available_at)` for worker polling. Job types in use: `RECEIPT_EXTRACTION`, created `PENDING` at upload. The worker that runs it arrives in Phase 2.

## 3. Relationship Sketch

```text
Organization
  |-- Users -- EmployeeProfile
  |-- ExpenseCategories
  |-- PolicySets -- PolicyRules
  |
  |-- Receipt -- ReceiptExtraction
        |
        +-- ExpenseDraft
              |-- DuplicateCandidates
              |-- PolicyEvaluation -- RuleResults
              |-- ExpenseDecision
              |
              +-- ExpenseClaim -- ApprovalRequests -- ApprovalActions
                                  |
                                  +-- ExportJobs

All consequential entities/actions -> AuditEvents
```

## 4. Data Retention Questions
Define before production:
- Receipt retention period.
- Audit retention period.
- LLM request/response metadata retention.
- Deletion/anonymization behavior for terminated employees.
- Legal hold support if needed.
