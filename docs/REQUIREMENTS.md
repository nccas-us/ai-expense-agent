# Requirements

## 1. Purpose
The AI Expense Agent reduces manual employee expense processing while preserving financial controls, explainability, and auditability.

## 2. Personas
### Employee
- Uploads receipt/invoice.
- Reviews extracted fields.
- Supplies missing business purpose/project/client information.
- Submits or confirms expense claim.
- Tracks status.

### Manager / Approver
- Reviews claims requiring approval.
- Sees receipt, extracted data, policy findings, duplicate/risk findings, and AI explanation.
- Approves, rejects, or requests clarification.

### Finance / Administrator
- Configures categories and expense policies.
- Reviews exceptions and higher-risk claims.
- Views audit history.
- Configures ERP/accounting integration.

### Auditor / Compliance Reviewer
- Has read-only access to approved claims and immutable audit history according to authorization policy.

## 3. Functional Requirements

### FR-001 Receipt Intake — P0
The system shall accept JPEG, PNG, HEIC-converted image, and PDF receipt/invoice uploads through an API.

Acceptance criteria:
- Supported file type and size are validated.
- Original artifact is retained.
- SHA-256 hash is calculated.
- Upload receives a unique `receipt_id`.
- Malware scanning interface is supported before production release.

### FR-002 Receipt Extraction — P0
The system shall extract, where available:
- Merchant/vendor.
- Transaction date.
- Total amount.
- Currency.
- Tax.
- Tip.
- Line items.
- Payment/card hints.
- Receipt/invoice number.

Acceptance criteria:
- Output conforms to a typed schema.
- Important fields include confidence/provenance where feasible.
- Invalid model output is rejected and retried/fallback-handled, never silently accepted.

### FR-003 Employee Clarification — P0
The system shall identify missing or low-confidence required information and request clarification before submission.

Examples:
- Missing business purpose.
- Ambiguous total.
- Currency uncertainty.
- Missing attendee/client data for configured meal policy.

### FR-004 Categorization — P0
The system shall recommend a configured expense category and record confidence/reason.

### FR-005 Duplicate Detection — P0
The system shall flag likely duplicate expenses using multiple signals, including:
- Exact receipt hash.
- Employee.
- Merchant.
- Amount/currency.
- Transaction date/time window.
- Receipt/invoice number.

The system shall not rely solely on semantic LLM judgment for duplicate determination.

### FR-006 Policy Evaluation — P0
The system shall evaluate expenses against versioned company policy rules.

Initial policy rule types:
- Maximum amount by category.
- Receipt required above threshold.
- Allowed/disallowed categories.
- Date age limit.
- Weekend/holiday warning (configurable).
- Alcohol/entertainment restriction flags when identified.
- Manager approval threshold.
- Finance approval threshold.

Each result shall contain:
- Rule ID/version.
- PASS/WARN/FAIL.
- Human-readable explanation.
- Relevant values.

### FR-007 Decision Recommendation — P0
The system shall combine extraction confidence, validation, duplicate signals, policy results, and configured thresholds into one decision:
- `AUTO_PROCESS`
- `REVIEW`
- `REJECT_RECOMMENDATION`

The LLM may contribute qualitative observations, but deterministic rules control authority thresholds.

### FR-008 Expense Claim Lifecycle — P0
Statuses:
- `DRAFT`
- `NEEDS_INFO`
- `READY`
- `PENDING_APPROVAL`
- `APPROVED`
- `REJECTED`
- `EXPORT_PENDING`
- `EXPORTED`
- `EXPORT_FAILED`

State transitions must be validated on the server.

### FR-009 Approval Workflow — P0
The system shall route claims to configured approvers based on employee, department, category, amount, and policy outcome.

Approver actions:
- Approve.
- Reject with reason.
- Request clarification.

### FR-010 Audit Trail — P0
Every consequential action shall produce an immutable audit event containing actor, action, timestamp, target entity, and safe metadata.

AI-related audit data shall include:
- Model provider/model identifier.
- Prompt/template version.
- Tool calls.
- Structured decision result.
- Policy version.
- Human override/final disposition.

Do not store hidden chain-of-thought. Store concise decision rationale and structured evidence instead.

### FR-011 ERP/Accounting Integration — P1
Provide a pluggable adapter interface capable of exporting an approved expense claim.

Initial implementations:
1. Mock adapter for development/testing.
2. One real connector selected later (candidate: ERPNext/Frappe or QuickBooks).

### FR-012 Notifications — P1
Support notification adapters for events such as clarification request, approval request, rejection, and export failure.

### FR-013 Search and Reporting — P1
Allow authorized users to search/filter claims by employee, status, date, category, amount, and policy outcome.

### FR-014 Corporate Card Matching — P2
Match extracted expenses to imported corporate-card transactions using amount, date, merchant, currency, and employee/card mapping.

### FR-015 Conversational Assistant — P2
Allow natural-language questions such as:
- "What is the status of my latest expense?"
- "Why does this expense need review?"
- "What policy rule did I violate?"

Answers must respect authorization and use system data/tools rather than invented information.

## 4. Non-Functional Requirements

### NFR-001 Security
- TLS in production.
- Strong authentication and role-based authorization.
- Least-privilege service credentials.
- Encryption at rest through platform capabilities.
- No secrets in repository or logs.

### NFR-002 Privacy
- Minimize PII supplied to LLM providers.
- Configurable retention of receipt artifacts and model interaction metadata.
- Redact sensitive payment information beyond what the workflow requires.

### NFR-003 Reliability
- Write endpoints use idempotency keys where retries are expected.
- Background/export jobs are retryable with bounded retries and dead-letter/error state.
- Failed AI calls must not corrupt expense state.

### NFR-004 Performance
MVP targets under normal load:
- CRUD API p95 under 500 ms excluding AI/file processing.
- Receipt processing should return asynchronous job/status when it exceeds normal request time.

### NFR-005 Auditability
For every final claim decision, the system can reconstruct:
- Source receipt.
- Extracted fields.
- User changes.
- Policies and versions evaluated.
- Duplicate findings.
- AI recommendation.
- Human actions.
- Export result.

### NFR-006 Maintainability
- Domain logic isolated from LLM/provider code.
- Provider/integration adapters use explicit interfaces.
- Migrations are version controlled.
- Public API is documented through OpenAPI.

### NFR-007 Observability
Track:
- Request/error rates.
- Receipt processing latency.
- AI latency/token/cost metrics where available.
- Extraction failure rate.
- Human review rate.
- Auto-processing rate.
- Policy failure frequency.
- ERP export failures.

## 5. Success Metrics
Initial product metrics:
- >= 95% correct extraction of merchant/date/total on supported clean receipts in evaluation set.
- >= 99% precision for exact duplicate hash detection.
- No unauthorized claim access in security tests.
- 100% consequential state changes create audit events.
- Reduction in median manual data-entry fields by >= 80% on evaluation workflow.
- Human override rate on auto-processing recommendations monitored and kept below agreed threshold before enabling true automation.

## 6. Open Product Decisions
- First production ERP/accounting connector.
- Authentication provider for production.
- Customer tenancy model: single-tenant first vs multi-tenant SaaS.
- Supported jurisdictions and tax-specific rules.
- Whether any claim can be auto-approved, versus only auto-prepared for approval.
