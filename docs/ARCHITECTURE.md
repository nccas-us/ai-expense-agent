# Architecture

## 1. Architectural Style
Use a **modular monolith for the MVP** with explicit domain/application boundaries and adapter interfaces. This gives transactional simplicity and fast iteration while preserving a path to split services only when operational needs justify it.

Do not start with microservices.

## 2. System Context

```text
+-----------+       +-----------------------+
| Employee  |------>|                       |
+-----------+       |                       |
                    |   AI Expense Agent    |-----> LLM Provider (Claude)
+-----------+       |      Application      |
| Approver  |------>|                       |-----> Object Storage
+-----------+       |                       |
                    |                       |-----> PostgreSQL
+-----------+       |                       |
| Finance   |------>|                       |-----> ERP/Accounting
+-----------+       +-----------------------+
                              |
                              +-------------------> Email/Notifications
```

## 3. Logical Components

### API Layer
Responsibilities:
- HTTP contract.
- Authentication dependency.
- Request validation.
- Response mapping.
- Idempotency header handling.

Must not contain core business rules.

### Expense Domain
Responsibilities:
- Expense claim states and transitions.
- Money/category/business-purpose concepts.
- Validation invariants.

### Policy Domain
Responsibilities:
- Versioned deterministic expense rules.
- Rule evaluation result model.
- Policy configuration validation.

Implemented (ADR-014): `app/domain/policies/rules.py` (rule schemas and evaluators), `app/domain/expenses/duplicates.py` and `app/domain/expenses/decisions.py`, all pure functions. `app/services/policy_sets.py` administers versions; `app/services/expense_assessments.py` runs policy, duplicates and the decision for a draft and stores the evidence.

### Approval Domain
Responsibilities:
- Approval routing.
- Approver authorization.
- Approval/rejection/request-info transitions.

### AI Orchestrator
Responsibilities:
- Coordinate AI extraction/classification/tool calls.
- Validate structured model output.
- Track prompt/model versions.
- Apply bounded retries/fallback behavior.
- Never bypass application service authorization or deterministic policy checks.

### Application Services
Use-case orchestration such as:
- Process uploaded receipt.
- Submit claim.
- Review claim.
- Export approved claim.

### Repositories / Persistence
- PostgreSQL persistence.
- Transaction boundaries.
- Query implementations.

### Integrations
Ports/adapters for:
- LLM provider.
- Object storage.
- ERP/accounting system.
- Notifications.
- Optional OCR provider.

### Audit Service
Append-only logical event history for consequential activity.

## 4. Request/Processing Flow

### Upload and Process
```text
POST /receipts
  -> validate file
  -> store object
  -> calculate hash
  -> create Receipt record
  -> enqueue/start processing

Processor
  -> extraction provider
  -> schema validation
  -> normalization
  -> create ExpenseDraft
  -> duplicate service
  -> category service
  -> policy service
  -> decision service
  -> persist evidence + audit events
  -> return READY / NEEDS_INFO / REVIEW state
```

As built through Phase 4, the worker stops at the draft and its category. Duplicate detection, policy and the decision run synchronously when a draft is assessed (`POST /expense-drafts/{id}/assessments`, ADR-014): deterministic, no model call, one immutable assessment per run. Submission (Phase 5) will assess again rather than reuse a stale result.

### Approval
```text
Employee submits claim
  -> validate required fields
  -> recompute policy/decision if inputs changed
  -> determine approver(s)
  -> transition to PENDING_APPROVAL
  -> notify approver

Approver action
  -> verify actor authority
  -> approve/reject/request info
  -> append audit event
  -> if approved, mark export pending
```

As built (ADR-015): submission locks the draft and runs a fresh assessment in the same transaction as the claim, the first approval step, the audit events and the outbox notification. "Determine approvers" is the employee's admin-assigned approver, then the `FINANCE` pool when policy requires finance approval or the assessment recommends rejection; nothing is auto-approved. "Mark export pending" waits for Phase 6: approved claims stay `APPROVED`. A question from an approver moves the claim to `NEEDS_INFO` and unlocks the draft.

### ERP Export
```text
APPROVED claim
  -> integration adapter
  -> map canonical claim -> target payload
  -> send with idempotency/external reference
  -> store external ID + sanitized response metadata
  -> EXPORTED or EXPORT_FAILED
```

As built (ADR-016): approval queues an `export_jobs` row in its transaction. The worker claims it with a lease, builds the canonical `ApprovedExpenseClaim`, calls the configured `ExpenseExportAdapter` outside any transaction with the idempotency key `expense-claim:{claim_id}`, and finishes only if its `lease_token` still matches. Retries use exponential backoff; a final failure sets `EXPORT_FAILED` and notifies finance, who can retry with `POST /claims/{id}/export`. Only the mock adapter exists.

### Web UI (as built, ADR-018)
```text
Browser (React, web/) --same origin--> /api/v1 (FastAPI)
   dev: Vite :5173 proxies /api -> uvicorn :8000
   prod: reverse proxy serves web/dist and /api
```
The UI is a thin client: pages map to API calls, rules stay on the server, and visibility in the UI mirrors (never replaces) API authorization.

## 5. AI Boundary
All provider-specific implementation lives behind interfaces.

```python
class ReceiptExtractor(Protocol):
    async def extract(self, artifact: ReceiptArtifact) -> ReceiptExtraction: ...


class ExpenseClassifier(Protocol):
    async def classify(self, context: ExpenseContext) -> CategoryRecommendation: ...
```

Application/domain code must not import Anthropic SDK types.

As built (ADR-009): `ReceiptExtractionProvider` in `app/ai/providers/base.py` (sync), `ClaudeReceiptProvider`, `OllamaReceiptProvider` (local, ADR-011) and `MockReceiptProvider` behind it, and `ReceiptExtractor` in `app/ai/extractor.py` doing strict validation. The worker (ADR-010) is the only caller.

Phase 3 (ADR-013) adds `ExpenseCategorizationProvider` (text-only, `ClassificationPrompt`), implemented by the same three provider classes, and `ExpenseCategorizer` in `app/ai/categorizer.py`, which validates the output and rejects any category that wasn't offered. The worker builds one provider (`build_ai_provider`) for both tasks.

## 6. State Machine

```text
DRAFT
  |\
  | +--> NEEDS_INFO --> DRAFT/READY
  v
READY
  |
  v
PENDING_APPROVAL
  |       \
  |        -> REJECTED
  v
APPROVED
  |
  v
EXPORT_PENDING
  |       \
  |        -> EXPORT_FAILED --retry--> EXPORT_PENDING
  v
EXPORTED
```

Transitions must occur through service methods that enforce authorization and invariants.

As built (ADR-015): `DRAFT`/`NEEDS_INFO`/`READY` above are draft states (`expense_drafts.status` is `NEEDS_INFO` or `READY`). Claims start at `PENDING_APPROVAL` and move to `APPROVED`, `REJECTED` (final) or back to `NEEDS_INFO` when an approver asks a question; resubmission returns them to `PENDING_APPROVAL`. Since ADR-019 a claim is an expense report: `DRAFT` (assembled by the employee, with one or more expenses) → `PENDING_APPROVAL` on submission of the whole report, which re-assesses every expense and routes on the strictest. Lock order across submission, editing, approval and reassignment: approver assignment, report, drafts (by ID), approval request, export job. Export states (ADR-016): `APPROVED → EXPORT_PENDING → EXPORTED | EXPORT_FAILED`, and `EXPORT_FAILED → EXPORT_PENDING` on retry.

## 7. Data Storage
### PostgreSQL
Canonical business records, policies, approvals, audit events, processing metadata.

### Object Storage
Original receipts and optional derived thumbnails. Database stores immutable object key, content type, size, and hash.

As built (ADR-022): `ObjectStorage` (write-once) with `LocalFileStorage` for development and tests and `S3ObjectStorage` for production (`STORAGE_BACKEND=s3`; write-once enforced by S3 conditional writes). The bucket is private, encrypted and versioned.

### Cache/Redis
Not required for initial MVP. Add only if needed for background queue, distributed locks, rate limiting, or caching.

## 8. Async Processing
Receipt extraction can be asynchronous. Start with one of:
- FastAPI background task for local prototype only.
- A simple durable job table + worker for MVP production readiness.

Prefer a durable database-backed job record before introducing a separate message broker.

Implemented (ADR-010): `python -m app.worker` claims `processing_jobs` rows with `SELECT … FOR UPDATE SKIP LOCKED`, with leases, bounded retries and attempt-number fencing.

As of Phase 3 (ADR-013) the worker runs two job types: `RECEIPT_EXTRACTION`, whose success transaction also creates the expense draft and applies any merchant mapping, and `EXPENSE_CATEGORIZATION`, the AI fallback, re-armed when the employee changes the merchant. Lock order is draft row, then job row, in both the API and the worker.

Phase 5 (ADR-015) adds outbox delivery: the worker takes one due `notification_outbox` row with `FOR UPDATE SKIP LOCKED`, sends it through the `Notifier` port (`app/integrations/notifications/`) while holding the lock, and marks it `SENT` or schedules a retry (bounded, exponential). Delivery is at least once.

## 9. Multi-Tenancy
For an initial single-company/internal deployment, `organization_id` should still exist on business entities so migration to multi-tenant SaaS is possible.

Rules:
- Every repository query is organization-scoped.
- Never trust organization ID supplied by client without deriving/verifying it from authenticated context.
- Object storage keys are organization-scoped.

## 10. Deployment View
MVP production shape:

```text
Internet / Corporate Network
        |
   HTTPS / WAF
        |
+-------------------+
| FastAPI App       |----> Claude API
| + Worker process  |----> S3-compatible storage
+---------+---------+
          |
     PostgreSQL
          |
   Backup / PITR
```

The API and worker can initially be the same codebase deployed as separate process commands.

As built (ADR-021, `docs/DEPLOYMENT.md`): one server runs `docker-compose.prod.yml`. Caddy terminates TLS, serves the UI and proxies `/api`; the API and the worker run the same image; a one-shot `migrate` service applies migrations before they start; Postgres runs alongside. Receipts are in a versioned S3 bucket (ADR-022), and nightly database dumps go to a separate S3 bucket. The managed shape above (load balancer and WAF, several API instances, RDS with point-in-time recovery) is the next step when one machine is no longer enough.

## 11. Failure Strategy
- LLM unavailable: processing enters retry/error state; original receipt remains safe.
- Invalid LLM output: schema rejection + bounded retry, then human review.
- ERP unavailable: claim remains approved; export retries separately. Implemented: the claim sits in `EXPORT_PENDING` (or `EXPORT_FAILED` after the retry budget) and its approval is never undone (ADR-016).
- Duplicate uncertainty: route to review, never automatically discard.
- Policy service error: fail closed into review, not auto-process. Implemented as: no active policy set, a missing input, or an uncovered currency all yield `REVIEW` (ADR-014).

## 12. Evolution Triggers
Consider separate services only when justified by evidence:
- Receipt processing needs independent scaling.
- ERP integrations require isolation due to reliability/vendor constraints.
- Audit/compliance storage requires separate retention/security boundary.
- Multiple teams need independent release ownership.
