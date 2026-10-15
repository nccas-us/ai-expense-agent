# Roadmap

## Phase 0 — Repository and Architecture Baseline
**Status:** Complete (2026-10-10).

Goal: runnable project skeleton with no AI dependency required for basic tests.

Deliverables:
- Python project + `pyproject.toml`.
- FastAPI app.
- `/health` endpoint.
- Settings/config structure.
- PostgreSQL Docker Compose.
- SQLAlchemy + Alembic.
- Test framework.
- CI baseline.
- `.env.example` and `.gitignore`.

Exit criteria:
- App starts locally.
- Tests pass.
- Database migration runs.

## Phase 1 — Receipt Intake and Canonical Data
**Status:** Complete (2026-10-11). See ADR-007 and ADR-008.

Goal: reliably ingest and store receipts.

Deliverables:
- Receipt upload endpoint.
- File validation.
- Object storage abstraction + local implementation.
- SHA-256 hashing.
- Receipt DB model/repository.
- Processing job model.
- Audit events for upload.

Exit criteria:
- Upload retry is idempotent.
- Duplicate hash is detectable.
- Tests cover invalid file and authorization cases.

## Phase 2 — AI Extraction
**Status:** Complete (2026-10-12), see ADR-009 and ADR-010. Exit criterion 1 is met and tested. The evaluation baseline is recorded (TESTING_EVALUATION §3): 0.963 primary-field accuracy on clean receipts, with no wrong or hallucinated values.

Goal: turn receipt into validated structured fields.

Deliverables:
- AI provider interface.
- Anthropic provider implementation.
- Receipt extraction schema.
- Extraction prompt/versioning.
- Mock provider for tests.
- Low-confidence/missing-field handling.
- Evaluation fixtures.

Exit criteria:
- Model output never enters domain without schema validation.
- Evaluation baseline recorded.

## Phase 3 — Expense Draft + Categorization
**Status:** Implemented (2026-10-12), see ADR-013. Not yet done: a categorization evaluation set (TESTING_EVALUATION §5), so the 0.85 auto-apply threshold is uncalibrated.

Goal: produce an employee-reviewable expense draft.

Deliverables:
- Expense categories.
- Draft lifecycle.
- Deterministic merchant mapping.
- AI category recommendation fallback.
- Employee corrections.
- Re-evaluation when material fields change.

## Phase 4 — Duplicate and Policy Engine
**Status:** Implemented (2026-10-13), see ADR-014. Duplicates are compared against earlier drafts until claims exist (Phase 5); there is no duplicate-detection evaluation set yet (TESTING_EVALUATION §6).

Goal: detect risky/invalid claims deterministically.

Deliverables:
- Duplicate candidate service.
- Versioned policy sets/rules.
- Initial rule types.
- Policy evaluation evidence.
- Decision service (`AUTO_PROCESS`, `REVIEW`, `REJECT_RECOMMENDATION`).

Exit criteria:
- Boundary tests cover configured thresholds.
- Confirmed policy failures cannot be overridden by the LLM.

## Phase 5 — Claims and Human Approval
**Status:** Implemented (2026-10-13), see ADR-015. No claim is auto-approved; routing is manager plus finance when policy requires it (no department rules yet); the only notifier logs.

Goal: complete controlled expense workflow.

Deliverables:
- Claim creation/submission.
- Approval routing.
- Approver inbox endpoints.
- Approve/reject/request-info actions.
- Immutable action/audit history.
- Notification interface + mock/log adapter.

## Phase 6 — ERP/Accounting Integration
**Status:** Implemented (2026-10-13), see ADR-016 and ADR-017: canonical adapter interface, mock adapter, retryable fenced export job, idempotency key and external references, plus QuickBooks Online and ERPNext adapters (journal entries), both verified against live instances with opt-in tests.

Goal: export approved claims without coupling the domain to a vendor.

Deliverables:
- Canonical export adapter interface.
- Mock adapter.
- Retryable export job.
- Idempotency and external references.
- Select and implement first real adapter.

Candidate first adapters:
- ERPNext/Frappe.
- QuickBooks Online.

## Phase 7 — Web UI
**Status:** Implemented (2026-10-14), see ADR-018, except production login: sign-in uses development bearer tokens until an OIDC provider is chosen.

Goal: usable employee/approver experience.

Deliverables:
- Login integration.
- Receipt upload.
- Draft correction.
- Status tracking.
- Approver inbox/review evidence.
- Admin policy editor (basic).

## Phase 8 — Pilot Hardening
Goal: limited real-user pilot.

Deliverables:
- OIDC production auth. Done (ADR-020): passwords, Google and any OIDC provider, invitation-only accounts, cookie sessions.
- Object-storage production adapter. Done (ADR-022): S3 (write-once with conditional writes), used in production.
- Malware scanning.
- Monitoring dashboards/alerts.
- Backup/restore runbook. Done for the single-server deployment (ADR-021, `docs/DEPLOYMENT.md`): Docker images, production compose, Caddy TLS, backup and restore scripts.
- Privacy/security review.
- Evaluation and human-override dashboards.
- Rate limits and operational limits.

## Phase 9 — Advanced Agent Features
Only after pilot evidence:
- Corporate card transaction matching.
- Conversational expense assistant.
- Natural-language policy authoring with validation/approval.
- More ERP/accounting adapters.
- Optional LangGraph/checkpointing for long-running/resumable workflows.
- Optional multi-tenant SaaS isolation hardening.

## Recommended First 5 Claude Code Tasks
1. `Bootstrap Phase 0 exactly as described in docs/ROADMAP.md.`
2. `Implement Receipt model, local object storage adapter, and POST /api/v1/receipts with tests.`
3. `Add durable ProcessingJob and receipt SHA-256 duplicate detection with idempotency tests.`
4. `Create AIProvider and ReceiptExtractor abstractions plus a deterministic mock provider; no live Claude calls yet.`
5. `Implement Anthropic receipt extraction behind the interface with Pydantic validation and an opt-in real-model evaluation script.`
