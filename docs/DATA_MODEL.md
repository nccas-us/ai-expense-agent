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

**Implementation status (Phase 7):** `receipts`, `processing_jobs` and `audit_events` exist (migration `0002`); `receipt_extractions` was added in `0003`; `expense_categories`, `merchant_category_mappings`, `expense_drafts`, `expense_draft_revisions` and `category_recommendations` in `0004` (ADR-013); `policy_sets`, `policy_rules`, `expense_assessments`, `policy_rule_results` and `duplicate_findings` in `0005` (ADR-014); `approver_assignments`, `expense_claims`, `approval_requests`, `approval_actions` and `notification_outbox` in `0006` (ADR-015); `export_jobs` in `0007` (ADR-016); `expense_claim_items` and the report columns in `0008` (ADR-019); `organizations`, `users`, `password_credentials`, `user_identities`, `auth_links`, `user_sessions` and `oidc_login_requests` in `0009` (ADR-020). `organization_id` and user ID columns are plain UUIDs, not foreign keys, because `organizations` and `users` tables don't exist yet. Identities come from the auth stub (ADR-007). Add the FKs when those tables are introduced.

## 2. Core Entities

### Organization (implemented, migration 0009)
- `id`
- `name`
- `created_at`
- Planned: `default_currency`

Migration 0009 created a row for every organization ID already used by application data. Other tables' `organization_id` columns don't have foreign keys yet.

### User (implemented, migration 0009)
- `id`
- `organization_id` (FK)
- `email` (trimmed, lower-case; **unique** system-wide)
- `display_name`
- `roles` (array of `EMPLOYEE`, `APPROVER`, `FINANCE`, `ADMIN`, `AUDITOR`; at least one)
- `status` (`INVITED`, `ACTIVE`, `DISABLED`)
- `last_sign_in_at`, `created_at`, `updated_at`

Development tokens (ADR-007) carry user IDs that have no row here.

### PasswordCredential (implemented, migration 0009)
- `user_id` (PK, FK)
- `password_hash` (Argon2id PHC string)
- `failed_attempts`, `locked_until`
- `updated_at`

### UserIdentity (implemented, migration 0009)
A sign-in through an OIDC provider, linked to a user.
- `id`, `user_id` (FK)
- `provider`, `subject` (**unique** together)
- `email` (as the provider reported it when linked; display only)
- `created_at`, `last_used_at`

Unique `(user_id, provider)`: one account per provider per user.

### AuthLink (implemented, migration 0009)
One-time invitation or password-reset link.
- `id`, `user_id` (FK)
- `purpose` (`INVITE`, `PASSWORD_RESET`)
- `token_hash` (SHA-256, **unique**; the token itself is never stored)
- `created_by`, `created_at`, `expires_at`, `used_at`, `revoked_at`

### UserSession (implemented, migration 0009)
- `id`, `user_id` (FK)
- `token_hash` (SHA-256 of the cookie value, **unique**)
- `method` (`PASSWORD` or the provider name)
- `created_at`, `last_seen_at`, `expires_at`, `revoked_at`

### OidcLoginRequest (implemented, migration 0009)
One authorization-code round trip: `id`, `provider`, `state_hash` (unique), `nonce`, `code_verifier`, `intent` (`LOGIN`, `LINK`), `user_id` (for `LINK`), `created_at`, `expires_at` (10 minutes), `used_at`.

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

### PolicySet (implemented, migration 0005)
One complete version of an organization's policy (ADR-014). Created with all its rules and never edited: a change is a new version. Only the lifecycle columns change (trigger `policy_sets_guard`); rows are never deleted.
- `id`
- `organization_id`
- `name`
- `version` (per organization and name, from 1)
- `description`
- `status` (`DRAFT`, `ACTIVE`, `RETIRED`; a `RETIRED` set can be re-activated)
- `created_by_user_id`
- `activated_at`, `activated_by_user_id`, `retired_at`
- `created_at`, `updated_at`

Unique:
- `(organization_id, name, version)`
- `(organization_id) WHERE status = 'ACTIVE'`: at most one active set per organization.

### PolicyRule (implemented, migration 0005)
Immutable (trigger `policy_rules_immutable`).
- `id`
- `organization_id`
- `policy_set_id` (FK)
- `position` (evaluation and display order)
- `rule_code` (`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`, unique within the set)
- `rule_type` (`CATEGORY_AMOUNT_LIMIT`, `DISALLOWED_CATEGORY`, `EXPENSE_AGE_LIMIT`, `WEEKEND_OR_HOLIDAY`, `APPROVAL_THRESHOLD`)
- `configuration_json` (the whole validated rule; schemas in `app/domain/policies/rules.py`; replaces `priority`/`active` from the sketch: order is `position`, and a rule is turned off by a new version without it)

### ExpenseAssessment (implemented, migration 0005)
Policy evaluation, duplicate check and decision for one draft version, in one record (merges the `PolicyEvaluation` and `ExpenseDecision` sketches). Immutable (trigger); every run appends a new one.
- `id`
- `organization_id`
- `draft_id` (FK) + `draft_version` (the revision of that version holds the values evaluated)
- `policy_set_id` (FK; null when no set was active) + `policy_status` (`PASS`/`WARN`/`FAIL`, the worst rule result; null together)
- `decision` (`AUTO_PROCESS`, `REVIEW`, `REJECT_RECOMMENDATION`)
- `reason_codes_json` (every applicable `DecisionReason`)
- `required_approvals_json` (`MANAGER`, `FINANCE`)
- `evaluation_date` (UTC date the date rules used)
- `decision_config_version` (`decision-v1`), `duplicate_config_version` (`duplicate-detection-v1`)
- `actor_type` + `actor_id`
- `created_at`

Index: `(organization_id, draft_id, created_at)`; the API returns the latest.

### PolicyRuleResult (implemented, migration 0005)
Immutable (trigger).
- `id`
- `organization_id`
- `assessment_id` (FK)
- `policy_rule_id` (FK)
- `position`, `rule_code`, `rule_type` (copied for readability)
- `result` (`PASS`, `WARN`, `FAIL`)
- `reason_code` (e.g. `OVER_LIMIT`, `CURRENCY_NOT_COVERED`, `INPUT_MISSING`)
- `message` (deterministic template; never receipt text)
- `evidence_json` (compared values, e.g. amount, currency, limit)
- `approval_level` (set on non-PASS results that need a specific approver)
- `created_at`

Unique: `(assessment_id, policy_rule_id)`.

### DuplicateFinding (implemented, migration 0005)
An earlier draft that matched (was `DuplicateCandidate`; `candidate_claim_id` becomes a claim reference in Phase 5). Immutable (trigger); dismissing or confirming one is a reviewer action recorded separately in Phase 5, so there is no `status` column.
- `id`
- `organization_id`
- `assessment_id` (FK)
- `draft_id` (FK) + `candidate_draft_id` (FK)
- `position`
- `strength` (`DEFINITIVE`, `HIGH`, `MEDIUM`; replaces a numeric `score`)
- `signals_json` (`SAME_RECEIPT_FILE`, `SAME_RECEIPT_NUMBER`, `SAME_EMPLOYEE`, `SAME_MERCHANT`, `SAME_AMOUNT`, `SAME_DATE`, `NEAR_DATE`)
- `day_difference`
- `created_at`

Unique: `(assessment_id, candidate_draft_id)`. Index: `(organization_id, candidate_draft_id)`.

Duplicate lookups use `ix_expense_drafts_org_currency_amount`, `ix_receipt_extractions_org_receipt_number` and the existing `(organization_id, sha256)` receipt index.

### ApproverAssignment (implemented, migration 0006)
Who approves an employee's claims (their manager), set by an admin (ADR-015). Stands in for `EmployeeProfile.manager_user_id` until users and employee profiles exist.
- `id`
- `organization_id`
- `employee_user_id` (unique per organization)
- `approver_user_id` (check: not the employee)
- `updated_by_user_id`
- `created_at`, `updated_at`

### ExpenseClaim — the expense report (implemented, migrations 0006, 0008)
A report: title, how the employee is reimbursed, and one or more expenses (`ExpenseClaimItem`). Assembled as `DRAFT`, then submitted, approved and exported as a whole (ADR-019). A resubmission after a question increments `submission_number`.
- `id`
- `organization_id`
- `employee_user_id`
- `title`
- `status` (`DRAFT`, `PENDING_APPROVAL`, `NEEDS_INFO`, `APPROVED`, `REJECTED`, `EXPORT_PENDING`, `EXPORTED`, `EXPORT_FAILED`)
- `submission_number` (0 until first submitted)
- `reimbursement_method` (`ZELLE`, `CHECK`), `zelle_account`, `check_payable_to`, `check_address_line1`, `check_address_line2`, `check_city`, `check_state`, `check_postal_code` (personal financial data: shown to the employee, finance and admin only; never audited or exported)
- Set at submission: `currency`, `total_amount`, `decision` (the strictest item decision), `approval_plan_json`, `routing_config_version`, `submitted_at` (a check constraint requires them outside `DRAFT`)
- `decided_at` (set on APPROVED/REJECTED)
- `created_at`, `updated_at`

Migration 0008 moved the per-expense columns (`draft_id`, `receipt_id`, `draft_version`, `assessment_id`, `merchant`, `transaction_date`, `amount`, `category_id`, `business_purpose`, `project_code`, `client_name`) to the items, turning each existing claim into a one-expense report. Indexes: `(organization_id, employee_user_id, created_at)`, `(organization_id, status, created_at)`.

### ExpenseClaimItem (implemented, migration 0008)
One expense of a report.
- `id`
- `organization_id`
- `claim_id` (FK), `draft_id` (FK, **unique**: an expense is in at most one report), `receipt_id` (FK)
- `position`
- Copied at submission: `draft_version`, `assessment_id` (FK), `decision`, `merchant`, `transaction_date`, `amount` + `currency`, `category_id` (FK), `business_purpose`, `project_code`, `client_name`
- `created_at`

Index: `(claim_id, position)`.

### ApprovalRequest (implemented, migration 0006)
One step of one submission, opened one at a time.
- `id`
- `organization_id`
- `claim_id` (FK), `submission_number`, `sequence` (from 1)
- `level` (`MANAGER`, `FINANCE`)
- `approver_user_id` **or** `approver_role` (`FINANCE` pool); exactly one is set
- `status` (`PENDING`, `APPROVED`, `REJECTED`, `INFO_REQUESTED`, `CANCELLED`; `CANCELLED` = moved to a new approver)
- `completed_by_user_id`, `completed_at` (null exactly while `PENDING`)
- `created_at`

Unique: `(claim_id) WHERE status = 'PENDING'`. Indexes for the inbox: `(organization_id, approver_user_id, status)`, `(organization_id, approver_role, status)`.

### ApprovalAction (implemented, migration 0006)
Immutable (trigger `approval_actions_immutable`).
- `id`
- `organization_id`
- `approval_request_id` (FK), `claim_id` (FK)
- `actor_user_id`
- `action` (`APPROVE`, `REJECT`, `REQUEST_INFO`)
- `reason_code` (rejections only: `NOT_BUSINESS_RELATED`, `POLICY_VIOLATION`, `DUPLICATE`, `INSUFFICIENT_DOCUMENTATION`, `OTHER`)
- `comment` (≤ 1000 chars, card numbers masked; the question for `REQUEST_INFO`)
- `created_at`

### NotificationOutbox (implemented, migration 0006)
Written in the same transaction as the change it reports; delivered by the worker (at least once). IDs only, no claim content.
- `id`
- `organization_id`
- `event_type` (`APPROVAL_REQUESTED`, `INFO_REQUESTED`, `CLAIM_APPROVED`, `CLAIM_REJECTED`, `EXPORT_FAILED`)
- `recipient_user_id` **or** `recipient_role`
- `claim_id` (FK), `approval_request_id` (FK, nullable)
- `status` (`PENDING`, `SENT`, `FAILED`), `attempt_count`, `available_at`, `last_error_code`, `sent_at`
- `created_at`

Index: `(status, available_at)`.

### ExportJob (implemented, migration 0007)
Export of one approved claim to one target (ADR-016). Leased and fenced like `ProcessingJob`.
- `id`
- `organization_id`
- `claim_id` (FK)
- `adapter_type` (`mock`, `quickbooks`, `erpnext`)
- `idempotency_key` (`expense-claim:{claim_id}`; sent on every attempt)
- `status` (`PENDING`, `RUNNING`, `RETRY_WAIT`, `SUCCEEDED`, `FAILED`)
- `attempt_count`, `available_at`, `locked_at`
- `lease_token` (the running attempt's fencing token)
- `external_reference` (set exactly when `SUCCEEDED`)
- `last_error_code`
- `completed_at`
- `created_at`, `updated_at`

Unique:
- `(organization_id, adapter_type, idempotency_key)`: one export per claim and target.

Index: `(adapter_type, status, available_at)` for the worker; `(organization_id, claim_id)`.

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
  |-- Users -- EmployeeProfile (today: ApproverAssignments)
  |-- PolicySets -- PolicyRules
  |
  |-- ExpenseCategories -- MerchantCategoryMappings
  |
  |-- Receipt -- ReceiptExtraction
        |
        +-- ExpenseDraft -- ExpenseDraftRevisions
              |-- CategoryRecommendations
              |-- ExpenseAssessments -- PolicyRuleResults (-> PolicyRules)
              |                      \- DuplicateFindings (-> earlier ExpenseDraft)
              |
              +-- ExpenseClaimItem -- ExpenseClaim (report) -- ApprovalRequests -- ApprovalActions
              |                 \- NotificationOutbox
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
