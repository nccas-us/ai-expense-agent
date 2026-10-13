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

**Implementation status (Phase 3):** `receipts`, `processing_jobs` and `audit_events` exist (migration `0002`); `receipt_extractions` was added in `0003`; `expense_categories`, `merchant_category_mappings`, `expense_drafts`, `expense_draft_revisions` and `category_recommendations` in `0004` (ADR-013). `organization_id` and user ID columns are plain UUIDs, not foreign keys, because `organizations` and `users` tables don't exist yet. Identities come from the auth stub (ADR-007). Add the FKs when those tables are introduced.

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

### ReceiptExtraction (implemented, migration 0003)
One successful, schema-validated extraction (ADR-009, ADR-010). Immutable: a `BEFORE UPDATE OR DELETE` trigger (`receipt_extractions_immutable`) rejects edits; corrections belong on the expense draft (Phase 3).
- `id`
- `organization_id`
- `receipt_id` (FK `receipts`)
- `processing_job_id` (FK `processing_jobs`)
- `provider`, `model`, `prompt_version`, `validation_config_version`
- `status` (`COMPLETE`, `NEEDS_REVIEW`)
- `merchant`
- `transaction_date`
- `total_amount` + `currency`
- `tax_amount` + `tax_currency`
- `tip_amount` + `tip_currency`
- `receipt_number`
- `payment_hint_redacted` (at most the last four card digits)
- `line_items_json`
- `confidence_json` (per field, 0–1; absent key = no confidence given)
- `issues_json` (`[{code, field, details}]` from the deterministic assessment)
- `raw_structured_output_json` (sanitized, schema-validated)
- `model_request_id`, `latency_ms`, `input_tokens`, `output_tokens`
- `created_at`

Amounts are unconstrained `NUMERIC`, which keeps the scale printed on the receipt; CHECKs bound them to 12 integer digits and 4 decimals, matching the schema. Tax and tip carry their own currency columns because a receipt can disagree with itself; a mismatch is reported as `CURRENCY_MISMATCH`, not converted. CHECKs require every amount to have a currency and currencies to be three uppercase letters.

Index: `(organization_id, receipt_id, created_at)`; the API returns the latest row.

Never persist hidden chain-of-thought.

### ExpenseCategory (implemented, migration 0004)
- `id`
- `organization_id`
- `code` (`^[A-Z][A-Z0-9_]{1,31}$`, CHECK; immutable)
- `name`
- `description` (shown to the AI classifier)
- `active` (deactivated, never deleted)
- `external_mapping_json` (for ERP adapters, Phase 6)
- `created_at`, `updated_at`

Unique: `(organization_id, code)`.

### MerchantCategoryMapping (implemented, migration 0004)
Deterministic merchant → category rule (ADR-013).
- `id`
- `organization_id`
- `merchant_key` (normalized: NFKC, case-folded, punctuation collapsed; non-empty CHECK)
- `category_id` (FK `expense_categories`)
- `created_by_user_id`
- `created_at`

Unique: `(organization_id, merchant_key)`. Deleting a mapping doesn't change drafts that already used it.

### ExpenseDraft (implemented, migration 0004)
One per receipt, created by the extraction worker in the extraction's transaction. Mutable; every change bumps `version` and appends an `ExpenseDraftRevision`.
- `id`
- `organization_id`
- `employee_user_id` (the receipt's uploader)
- `receipt_id` (FK, **unique**)
- `extraction_id` (FK `receipt_extractions`: the evidence it was prefilled from)
- `status` (`NEEDS_INFO`, `READY`)
- `version` (≥ 1; was `source_version` in the original sketch)
- `merchant`
- `transaction_date`
- `amount` + `currency` (unconstrained `NUMERIC`, bounded like extractions; amount and currency are null together)
- `category_id` (FK) + `category_source` (`MERCHANT_MAPPING`, `AI`, `EMPLOYEE`; null together)
- `business_purpose`
- `project_code`
- `client_name`
- `field_sources_json` (`{"merchant"|"transaction_date"|"amount": "EXTRACTION"|"EMPLOYEE"}`)
- `issues_json` (`[{code, field, details}]` from `assess_draft`)
- `validation_config_version` (`expense-draft-validation-v1`)
- `created_at`
- `updated_at`

Index: `(organization_id, employee_user_id, created_at)`.

### ExpenseDraftRevision (implemented, migration 0004)
Full snapshot of a draft at one version. Immutable (trigger `expense_draft_revisions_immutable`).
- `id`
- `organization_id`
- `draft_id` (FK)
- `version`
- `actor_type` (`USER`, `SYSTEM`, `AI`) + `actor_id`
- `changed_fields_json` (field names)
- `snapshot_json` (every draft field, JSON-safe)
- `created_at`

Unique: `(draft_id, version)`.

### CategoryRecommendation (implemented, migration 0004)
One recommendation for a draft version (FR-004). Immutable (trigger `category_recommendations_immutable`).
- `id`
- `organization_id`
- `draft_id` (FK)
- `draft_version` (the version whose merchant was classified)
- `source` (`MERCHANT_MAPPING`, `AI`)
- `category_id` (FK; null when the model found no fitting category)
- `confidence` (0–1, AI only)
- `applied` (whether it set the draft's category)
- `merchant_mapping_id` (no FK, so it survives mapping deletion; required for `MERCHANT_MAPPING`)
- `rationale` (≤ 300 chars, card numbers masked; never hidden reasoning)
- `config_version` (`categorization-v1`)
- `provider`, `model`, `prompt_version` (required for `AI`), `model_request_id`, `latency_ms`, `input_tokens`, `output_tokens`
- `created_at`

Index: `(organization_id, draft_id, created_at)`; the API returns the latest by `draft_version`.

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

Actions in use (metadata never holds filenames, file contents or extracted values):
- `RECEIPT_UPLOADED` (actor `USER`): `content_type`, `size_bytes`, `sha256`, `processing_job_id`, `idempotency_key_supplied`, `exact_duplicate_of[]`.
- `RECEIPT_EXTRACTED` (actor `AI`, no actor ID): `extraction_id`, `processing_job_id`, `attempt`, `provider`, `model`, `prompt_version`, `validation_config_version`, `status`, `issue_codes[]`.
- `RECEIPT_EXTRACTION_FAILED` (actor `SYSTEM`): `processing_job_id`, `attempts`, `error_code`, `provider`, `model`.
- `RECEIPT_EXTRACTED` also carries `expense_draft_id`.
- `EXPENSE_DRAFT_CREATED` (actor `SYSTEM`, entity `EXPENSE_DRAFT`): `receipt_id`, `extraction_id`, `version`, `status`, `issue_codes[]`.
- `EXPENSE_DRAFT_UPDATED` (actor `USER`): `version`, `changed_fields[]` (names), `material_change`, `status`, `issue_codes[]`.
- `EXPENSE_CATEGORY_RECOMMENDED` (actor `SYSTEM` for a mapping, or the editing `USER` when their merchant change triggered it; `AI` for the model): `recommendation_id`, `source`, `category_id`, `applied`, `draft_version`, `config_version`; mapping: `merchant_mapping_id`; AI: `processing_job_id`, `attempt`, `confidence`, `provider`, `model`, `prompt_version`.
- `EXPENSE_CATEGORIZATION_FAILED` (actor `SYSTEM`): `processing_job_id`, `attempts`, `draft_version`, `error_code`, `provider`, `model`.
- `EXPENSE_CATEGORY_CREATED` / `EXPENSE_CATEGORY_UPDATED` (actor `USER`, entity `EXPENSE_CATEGORY`): `code`; updates add `changed_fields[]`, `active`.
- `MERCHANT_MAPPING_CREATED` / `MERCHANT_MAPPING_DELETED` (actor `USER`, entity `MERCHANT_MAPPING`): `merchant_key`, `category_id`.

### ProcessingJob
- `id`
- `organization_id`
- `job_type`
- `entity_id`
- `status` (`PENDING`, `RUNNING`, `SUCCEEDED`, `FAILED`, `RETRY_WAIT`)
- `attempt_count`
- `entity_version` (nullable; the entity version a re-armable job runs for)
- `available_at`
- `locked_at`
- `last_error_code`
- `created_at`
- `updated_at`

Unique:
- `(organization_id, job_type, entity_id)`. One job per entity and type; retries reuse it and increment `attempt_count`.

Index: `(status, available_at)` for worker polling. Job types in use: `RECEIPT_EXTRACTION`, created `PENDING` at upload and run by `python -m app.worker` (ADR-010):

```text
PENDING --claim--> RUNNING --ok--> SUCCEEDED
                      |--retryable, attempts left--> RETRY_WAIT (available_at = now + backoff) --> RUNNING
                      |--non-retryable or attempts exhausted--> FAILED
RUNNING with locked_at older than the lease --reclaim--> RUNNING (attempt + 1), or FAILED (LEASE_EXPIRED)
```

`attempt_count` is incremented at claim and doubles as the fencing token: a worker may only finish the attempt it claimed.

`EXPENSE_CATEGORIZATION` (entity: the draft) is created when a new draft has no mapping match and the organization has active categories. When the employee changes the merchant it is re-armed: `PENDING`, `attempt_count = 0`, `entity_version` = the new draft version. The fence is (`attempt_count`, `entity_version`), so resetting the attempt count can't let a stale run finish. `last_error_code` may also be `EXPENSE_DRAFT_MISSING`.

## 3. Relationship Sketch

```text
Organization
  |-- Users -- EmployeeProfile
  |-- PolicySets -- PolicyRules
  |
  |-- ExpenseCategories -- MerchantCategoryMappings
  |
  |-- Receipt -- ReceiptExtraction
        |
        +-- ExpenseDraft -- ExpenseDraftRevisions
              |-- CategoryRecommendations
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
