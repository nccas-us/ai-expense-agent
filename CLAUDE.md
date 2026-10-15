# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Current Repository State
**Phases 0–7 are implemented (2026-10-14).** The real-model extraction baseline is in `evals/baselines/`; compare against it (`--baseline`) after any prompt, schema or model change. Categorization and duplicate detection have no evaluation sets yet. Phase 8 (pilot hardening) has started: sign-in with passwords, Google and other OIDC providers is built (ADR-020), and so is a single-server production deployment (ADR-021, `docs/DEPLOYMENT.md`). What exists today:
- `app/main.py`: the `create_app(settings)` factory. Settings, DB engine, session factory, storage and authenticator live on `app.state` (no module globals); dependencies in `app/api/dependencies.py` read from there.
- Web UI (ADR-018): `web/` (React 19 + TypeScript + Vite, no component library). A thin client: no business rules, every action authorized by the API, same origin as the API (Vite proxies `/api` in development; no CORS). Pages in `web/src/pages/`, API client and types in `web/src/api/`. Development sign-in with `DEV_AUTH_TOKENS` tokens held in `sessionStorage`.
- Endpoints: `/health`, `/ready`, `GET /me`, `GET /auth/config`, `POST /auth/login|logout|password`, `POST /auth/links/inspect|complete`, `GET /auth/oidc/{provider}/start|callback`, `GET|POST /users`, `PATCH /users/{id}`, `POST /users/{id}/invitation|password-reset`, `GET /expense-drafts`, `GET /receipts/{id}/content`, `POST /receipts`, `GET /receipts/{id}`, `GET /receipts/{id}/extraction`, `GET /processing-jobs/{id}`, `GET|PATCH /expense-drafts/{id}`, `GET|POST /expense-categories`, `PATCH /expense-categories/{id}`, `GET|POST /merchant-category-mappings`, `DELETE /merchant-category-mappings/{id}`, `POST /expense-drafts/{id}/assessments`, `GET /expense-drafts/{id}/assessment`, `GET|POST /policy-sets`, `GET /policy-sets/{id}`, `POST /policy-sets/{id}/validate`, `POST /policy-sets/{id}/activate`, `POST|PATCH|DELETE /claims[/{id}]`, `POST /claims/{id}/items`, `DELETE /claims/{id}/items/{draft_id}`, `POST /claims/{id}/submit`, `GET /claims/{id}/items/{draft_id}/assessment`, `GET /claims`, `GET /claims/{id}`, `GET /claims/{id}/audit-events`, `GET /approvals/inbox`, `POST /approval-requests/{id}/approve|reject|request-info`, `GET /approver-assignments`, `PUT|DELETE /approver-assignments/{employee_user_id}`, `POST /claims/{id}/export`, `GET /export-jobs/{id}`, all under `/api/v1`. `docs/API_SPEC.md` marks what's implemented and lists the error codes.
- How a request flows: route (`app/api/routes/`) -> service (`app/services/receipts.py`, which owns the transaction and commits) -> repositories (`app/persistence/repositories/`, every query takes `organization_id`). Routes contain no business logic.
- Errors: raise a `DomainError` subclass from `app/domain/errors.py` (stable `code`); `app/api/errors.py` maps it to an HTTP status and the API_SPEC §2 envelope. A new error type needs an entry in `_STATUS_BY_ERROR`, or it returns 500.
- Auth (ADR-020): `get_principal` -> `Principal` (user, org, roles), from the HttpOnly session cookie (`app/services/sign_in.py`, sessions checked against `user_sessions` on every request) or, in development and tests, a `DEV_AUTH_TOKENS` bearer token (`DevTokenAuthenticator`, ADR-007). Users, invitations, roles and reset links: `app/services/users.py` (`/users`, admin). Passwords: Argon2id (`app/security/passwords.py`). OIDC (Google via `GOOGLE_CLIENT_ID/SECRET`, others via `OIDC_PROVIDERS`): `app/security/oidc.py`, code flow + PKCE. `csrf_middleware` requires `X-CSRF-Protection: 1` on cookie-authenticated writes and sign-in POSTs. Never log or audit a password, token, code or link. First admin: `python -m app.cli bootstrap-admin`. Access rules live in `app/security/authorization.py`; unauthorized reads return `NotFound`, never 403.
- Audit: write an `AuditEvent` in the **same transaction** as the state change. The table is append-only, enforced by a DB trigger, so tests that need a clean slate use `TRUNCATE`.
- Storage (ADR-022): `ObjectStorage` protocol (write-once, plus `check()` for readiness), built by `app/integrations/storage/factory.py` from `STORAGE_BACKEND`: `LocalFileStorage` under `var/storage/` (gitignored; development and tests) or `S3ObjectStorage` (`s3.py`, the only module that imports boto3; `If-None-Match: *` makes S3 refuse overwrites; credentials only from boto3's default chain; production). The upload flow writes the artifact first, then commits the DB rows, and deletes the artifact if the commit fails (ADR-008).
- AI boundary (ADR-009): `app/ai/providers/` holds the provider port (`base.py`, sync), `claude.py` (the only module that imports `anthropic`; default model `claude-haiku-5-5`, ADR-012), `ollama.py` (local models, ADR-011; single-page PDFs rendered to PNG by `rasterize.py`) and `mock.py`. `app/ai/extractor.py` is the single place model output is validated (`app/ai/schemas.py`, strict Pydantic, card numbers redacted during validation). Deterministic checks live in `app/domain/receipts/extraction.py` (`assess_extraction`, versioned config). Money is `app/domain/money.py` (`Decimal` + ISO-4217).
- Prompt: `app/ai/prompts/receipt_extraction.py`. Changing the prompt, instruction or schema breaks `tests/unit/test_prompts.py` on purpose: bump `PROMPT_VERSION`, re-run the evaluation, then update the pinned fingerprint.
- Worker (ADR-010): `app/worker.py` runs `app/services/extraction.py`, which claims `processing_jobs` with `FOR UPDATE SKIP LOCKED`, calls the provider outside any transaction, and finishes only if `attempt_count` still matches (fencing). It writes `receipt_extractions` (immutable trigger), the expense draft and the audit events in one transaction. It also runs `app/services/categorization.py` (`EXPENSE_CATEGORIZATION` jobs, fenced on `attempt_count` + `entity_version`) `app/services/claim_exports.py` (`ExportJobRunner`: export jobs leased and fenced on `lease_token`, adapter called outside any transaction; only when `EXPORT_ADAPTER` isn't `none`) and `app/services/notifications.py` (delivers `notification_outbox` rows through the `Notifier` port; only `LogNotifier` exists). Only the worker reads `ANTHROPIC_API_KEY`.
- Expense reports (ADR-019): a claim is an expense report (`expense_claims` + `expense_claim_items`, one draft per item, a draft in at most one report). `DRAFT` while the employee assembles it; the whole report is submitted (`POST /claims/{id}/submit`; there is no per-draft submit), re-assessing every expense and routing on the strictest decision. Reimbursement (`app/domain/expenses/reimbursement.py`): Zelle (email or US mobile) or check (payee + US address). Those details go only to the owner, finance and admin, never to audit events, logs, notifications or the ERP export. Export posts one journal entry per report with a debit line per expense.
- Claims and approvals (ADR-015): `app/services/expense_claims.py` (`ExpenseClaimService` submit/read, `ApprovalService` inbox/actions, shared `ClaimWorkflow` that opens steps, audits and enqueues notifications without committing) and `app/services/approver_assignments.py` (admin-set approver per employee; changing it moves open manager steps). Routing and lifecycle rules are pure: `app/domain/approvals/routing.py`, `app/domain/expenses/claims.py`. No auto-approval: every claim needs its manager, plus the `FINANCE` pool when policy requires it or the assessment recommends rejection. Approval authority = step assignment + IdP role (`APPROVER` / `FINANCE`), never the payload; nobody acts on their own claim or fills two steps. Submission locks the draft; edits are allowed again only in `NEEDS_INFO`. Lock order: approver assignment, report (claim), drafts by ID, approval request, export job.
- Export (ADR-016): `app/integrations/accounting/` holds the vendor-neutral port (`ExpenseExportAdapter`, `ApprovedExpenseClaim`; `ExportUnavailable` retried, `ExportRejected` not), `MockExportAdapter`, and the real adapters `quickbooks.py` and `erpnext.py` (ADR-017: both post a journal entry debiting the category's mapped expense account and crediting a configured liability; QuickBooks sends a hex `requestid` and looks up a derived `DocNumber`, ERPNext looks up the key in `cheque_no`). Category mappings are set with `PATCH /expense-categories/{id}` `external_mapping`. QuickBooks refresh tokens rotate; `FileTokenStore` keeps the newest in `var/qbo/refresh_token`. Final approval queues an export (claim `EXPORT_PENDING`); every attempt sends `expense-claim:{claim_id}` as the idempotency key, and `export_jobs` is unique per (org, adapter, key). A real adapter must deduplicate by that key; vendor fields stay in the adapter and in `expense_categories.external_mapping_json`. `EXPORT_ADAPTER=mock` is refused in production. API tests default to `export_adapter="none"` (`tests/conftest.py`); export tests opt in.
- Expense drafts (ADR-013): `app/domain/expenses/` holds the deterministic rules (`assess_draft`, `normalize_merchant`, versioned configs). `app/services/expense_drafts.py` has `DraftEngine` (shared by the workers and the API, never commits) and `ExpenseDraftService` (PATCH). Per-field provenance (`EXTRACTION`/`EMPLOYEE`; category `MERCHANT_MAPPING`/`AI`/`EMPLOYEE`): an employee's category is never replaced. Every change bumps `version` and appends an immutable `expense_draft_revisions` snapshot; recommendations go to the immutable `category_recommendations`. Lock order is draft row, then job row; keep it that way or the API and worker can deadlock.
- Categorization prompt: `app/ai/prompts/expense_categorization.py`, pinned like the extraction prompt. The per-request schema restricts `category_code` to the offered codes; `app/ai/categorizer.py` rejects anything else.
- Policy, duplicates, decision (ADR-014): pure domain code in `app/domain/policies/rules.py` (strict rule schemas, one evaluator per `rule_type`; nothing from configuration is executed), `app/domain/expenses/duplicates.py` and `app/domain/expenses/decisions.py` (`decide` takes no model output, so the LLM can't override a `FAIL`). Rules fail safe: a missing input or uncovered currency is `WARN`, never `PASS`; an AI-sourced category always means `REVIEW`. `app/services/policy_sets.py` (immutable versions, one `ACTIVE` per org, advisory lock per org) and `app/services/expense_assessments.py` (synchronous, appends immutable `expense_assessments` + `policy_rule_results` + `duplicate_findings`). New rule types need a schema, an evaluator, the `RuleType` check constraint and boundary tests.
- Evaluation: `evals/` (not shipped in the wheel). Synthetic receipts in `evals/receipts_v1.json` are rendered to PDFs at run time; never commit receipt binaries there.
- Alembic head is `0009`. `migrations/env.py` imports `app.persistence.models`, so new models must be re-exported from `app/persistence/models/__init__.py`. Keep identifiers ≤ 63 characters (Postgres limit). Autogenerate can't produce triggers or functions; add them by hand.
- Deployment (ADR-021): `Dockerfile` (targets `app` and `proxy`), `docker-compose.prod.yml` (Caddy, `migrate`, API, worker, Postgres), `deploy/Caddyfile`, `deploy/production.env.example`, `deploy/backup.sh`, `deploy/restore.sh`. Production-only values are fixed in the compose file. Keep `.dockerignore` excluding `.env*` and `var/`. A new setting may need a line in `deploy/production.env.example`; a new external host the UI loads from needs the CSP in the Caddyfile.
- Not yet built: MFA, emailed invitations and self-service password reset (no email channel), user pickers on the approver screen (it takes raw user IDs), duplicate comparison against claims and duplicate dismissal, a real notification channel, categorization and duplicate evaluation sets, a retry endpoint for `FAILED` jobs (`POST /receipts/{id}/process`), PDF page limits, users/organizations tables (IDs aren't FKs yet), malware scanning, and department-based routing. Drafts exist only for extractions made after migration 0004 (no backfill).

Local gotchas:
- Docker Postgres is on host port **55432** because this machine already runs local Postgres servers on 5432 and 5433.
- AVG antivirus intercepts HTTPS, including inside `docker build` (pip and npm fail with certificate errors). To build the production images locally, use a scratch copy whose Dockerfile adds the AVG root certificate (`PIP_CERT`, `NODE_EXTRA_CA_CERTS`); never commit that. Git Bash also rewrites container paths such as `/app/var` in `docker compose exec` arguments: set `MSYS_NO_PATHCONV=1`.
- AVG antivirus intercepts HTTPS. The venv's upgraded pip (≥ 24.2) uses the Windows trust store; a fresh venv's bundled pip needs `--use-feature=truststore` for its first `pip install --upgrade pip`.
- On Windows, killing a `uvicorn --reload` parent process leaves its worker running on the port and serving **stale code**. If responses don't match the code (for example a bare `{"detail":"Not Found"}` instead of the error envelope), find leftover `spawn_main` python processes and stop them.
- `.env` is read only at startup; `--reload` watches `.py` files only. Restart the server (and worker) after editing `.env`.
- Ollama 0.40.3 can't load `llama3.2-vision:11b` ("unknown model architecture: 'mllama'"). `qwen2.5vl:7b` loads but is far less accurate than Claude (TESTING_EVALUATION §3). Mock Ollama in tests with `httpx2.MockTransport` (`tests/unit/test_ollama_provider.py`).
- The `anthropic` SDK pulls in `httpx2`, and Starlette's `TestClient` prefers it when installed, so tests type responses as `httpx2.Response`. Mock the Anthropic API with `httpx2.MockTransport` (see `tests/unit/test_claude_provider.py`), never with real calls.
- Uncommitted migrations may be edited, but `expense_test` keeps whatever version it last ran, and `upgrade head` won't notice the change. After editing an applied migration, downgrade it there too: `DATABASE_URL=postgresql+psycopg://expense:expense@localhost:55432/expense_test alembic downgrade <prev>`.

## Project Mission
Build a production-oriented **AI Expense Agent** that helps employees submit expenses and helps managers/finance teams review them safely and efficiently.

The core workflow is:

`Receipt/Invoice -> AI extraction -> validation -> categorization -> duplicate detection -> policy check -> confidence/risk decision -> human approval when required -> expense claim creation -> accounting/ERP integration -> audit trail`

This project should begin as a focused MVP, not a full ERP replacement.

## Product Principles
- **Human-in-the-loop by default for consequential actions.** The AI may recommend; configurable policy determines what can be auto-processed.
- **Deterministic controls beat prompts.** Monetary thresholds, required fields, approval limits, permissions, and policy rules belong in code/configuration.
- **Every AI decision must be explainable.** Store inputs, tool results, decision reason, model/version, confidence, and final human outcome.
- **Never trust model output directly.** Validate all structured output with schemas and business rules.
- **Idempotency is required.** Retried uploads, tool calls, webhooks, and submissions must not create duplicate expenses or payments.
- **Least privilege.** The agent must receive only the tools and data needed for the current task.
- **Privacy by design.** Receipts may contain sensitive personal and financial data. Do not log raw secrets or unnecessary PII.
- **Provider modularity.** Claude is the default LLM, but domain services must not depend directly on one model vendor.
- **Keep the MVP narrow.** Do not introduce multi-agent systems, vector databases, event buses, or elaborate infrastructure unless a concrete requirement needs them.

## MVP Scope
Implement these capabilities first:
1. Upload receipt image/PDF.
2. Extract merchant, date, total, currency, tax, tip, line items when available, and payment hints.
3. Validate required fields and detect low-confidence extraction.
4. Categorize expense.
5. Detect likely duplicate expense submissions.
6. Check expense against configurable company policy.
7. Produce a decision: `AUTO_PROCESS`, `REVIEW`, or `REJECT_RECOMMENDATION`.
8. Create an expense claim/draft.
9. Route review-required claims to an approver.
10. Capture approval/rejection and comments.
11. Maintain a complete immutable audit history.
12. Provide adapter interfaces for ERP/accounting integration; implement one mock adapter first.

## Non-Goals for MVP
Do not build these unless explicitly requested:
- Payroll.
- General ledger/accounting engine.
- Full travel booking.
- Corporate card issuing.
- Autonomous payment execution.
- Broad personal finance features.
- Multi-agent orchestration.
- RAG/vector search for simple policy rules that can be represented structurally.

## Preferred Technology Stack
### Backend
- Python 3.12+
- FastAPI
- Pydantic v2
- SQLAlchemy 2.x + Alembic
- PostgreSQL
- Pytest
- Ruff for linting and formatting (`ruff format`; no separate Black)
- mypy (with the Pydantic plugin) for type checking

### AI
- Anthropic Claude as default model provider.
- Use provider abstraction under `app/ai/providers/`.
- Use structured JSON/schema outputs wherever possible.
- Tool calls must map to typed application services, never arbitrary shell/database access.
- Start with an explicit orchestrator/state machine in application code.
- Add LangGraph only if checkpointing, complex branching, resumability, or long-running workflows clearly justify it.

### Frontend
For MVP, API-first is acceptable. If UI work is requested:
- React + TypeScript
- Vite
- Minimal component library
- Keep business rules on the backend.

### Infrastructure
- Docker Compose for local development.
- PostgreSQL container.
- Object storage abstraction; local filesystem (or the SeaweedFS `s3` compose profile) in development, S3 in production.
- Secrets only through environment variables/secret manager; never commit secrets.

## Repository Structure
Use this structure unless there is a strong reason to change it:

```text
ai-expense-agent/
├── CLAUDE.md
├── README.md
├── pyproject.toml
├── .env.example
├── docker-compose.yml
├── docker/postgres/init.sql   # creates expense_test DB
├── Dockerfile, docker-compose.prod.yml, deploy/   # production (ADR-021)
├── alembic.ini
├── migrations/              # Alembic env + versions/
├── .github/workflows/ci.yml
├── app/
│   ├── main.py
│   ├── api/
│   │   ├── routes/
│   │   └── dependencies.py
│   ├── domain/
│   │   ├── expenses/
│   │   ├── policies/
│   │   ├── approvals/
│   │   └── audit/
│   ├── services/
│   ├── ai/
│   │   ├── orchestrator.py
│   │   ├── schemas.py
│   │   ├── prompts/
│   │   └── providers/
│   ├── integrations/
│   │   ├── accounting/
│   │   ├── erp/
│   │   └── notifications/
│   ├── persistence/
│   │   ├── models/
│   │   └── repositories/
│   ├── security/
│   └── config.py
├── tests/
│   ├── unit/
│   ├── integration/
│   └── fixtures/
└── docs/
    ├── REQUIREMENTS.md
    ├── ARCHITECTURE.md
    ├── DESIGN.md
    ├── DATA_MODEL.md
    ├── API_SPEC.md
    ├── SECURITY.md
    ├── TESTING_EVALUATION.md
    ├── ROADMAP.md
    └── DECISIONS.md
```

## Domain Rules
- Money is stored using exact decimal types, never binary floating point.
- Every amount includes a currency.
- Preserve original receipt artifact and its hash.
- A duplicate check must use more than one signal (e.g. employee + merchant + amount + date + receipt hash).
- AI extraction confidence must be stored per important field where feasible.
- Policy evaluation must return machine-readable rule results, not only free text.
- Auto-processing must be controlled by configurable thresholds and rule outcomes.
- Payment execution is outside the MVP and must never be silently added.

## Agent Tool Contract
Initial agent tools should correspond to application services like:
- `extract_receipt(receipt_id)`
- `validate_expense(expense_draft)`
- `categorize_expense(expense_draft)`
- `find_duplicates(expense_draft)`
- `check_policy(expense_draft, employee_context)`
- `create_expense_claim(expense_draft)`
- `request_approval(claim_id, approver_id)`
- `get_claim_status(claim_id)`

Each tool must:
- Have typed input/output schemas.
- Validate authorization.
- Be idempotent where writes occur.
- Emit audit events.
- Avoid returning unnecessary sensitive data.
- Return explicit error types rather than vague strings.

## Decision Model
The orchestrator should produce one of:
- `AUTO_PROCESS`: all required data present, no policy violation, low risk, high confidence, within configured thresholds.
- `REVIEW`: uncertainty, missing information, warning-level policy issue, possible duplicate, or amount/risk requiring human approval.
- `REJECT_RECOMMENDATION`: clear disallowed policy outcome or confirmed duplicate. Human/process policy decides whether the system can finalize rejection.

Never let an LLM alone decide monetary thresholds, approval authority, or permission boundaries.

## Coding Standards
- Prefer small, testable functions and explicit interfaces.
- Favor domain/application services over putting business logic in API routes.
- Avoid global mutable state.
- Use dependency injection at module/application boundaries.
- Keep prompts versioned as files or named constants with tests around expected schemas.
- All public functions and domain models should have useful type annotations.
- Add comments for **why**, not obvious **what**.
- Do not suppress exceptions broadly. Convert expected failures to typed domain/application errors.
- Never print API keys, access tokens, receipt contents, or full sensitive payloads in logs.

## Testing Expectations
For each feature, add tests before considering it complete.
Minimum categories:
- Unit tests for deterministic domain/policy logic.
- Schema validation tests for LLM outputs.
- Mocked provider tests for AI orchestration.
- Integration tests for database repositories/API routes.
- Idempotency tests for write operations.
- Authorization tests for sensitive endpoints.
- Adversarial tests for prompt injection in receipt text and policy documents.

No test should require a paid external LLM call by default. Real-model evaluation belongs in an opt-in evaluation suite.

## Working With Claude Code
When starting a task:
1. Read `CLAUDE.md` and the relevant files in `docs/`.
2. Summarize the requested change and identify affected components.
3. Prefer the smallest coherent implementation.
4. State assumptions when requirements are ambiguous; do not silently invent major product behavior.
5. Implement code and tests together.
6. Run formatting/linting/tests relevant to changed code.
7. Report exactly what changed, tests run, and remaining risks/TODOs.

Before changing architecture, data model, security model, or public API:
- Read the corresponding document in `docs/`.
- Update the documentation in the same change.
- Add a short ADR-style note to `docs/DECISIONS.md` when the decision is significant.

## Commands
Keep this section current. All commands below were verified on 2026-10-10 and 2026-10-12 (Windows, Python 3.12). Activate the venv for your shell:

```bash
# setup
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1       # PowerShell
source .venv/Scripts/activate    # Git Bash
# source .venv/bin/activate      # macOS/Linux
pip install -e ".[dev]"
cp .env.example .env             # local dev config; .env is gitignored

# local stack (Postgres 16 on localhost:55432; creates `expense` and `expense_test` DBs)
docker compose up -d --wait

# database
alembic upgrade head
alembic revision --autogenerate -m "add receipts"   # new migration

# run API (factory form: importing app.main must not read env or open resources)
uvicorn --factory app.main:create_app --reload

# worker: receipt extraction + AI categorization + claim export + notification delivery (separate process; AI_PROVIDER=mock by default, works offline)
python -m app.worker            # poll forever (Ctrl+C finishes the current job, then exits)
python -m app.worker --once     # process due jobs, then exit

# first admin of an organization; prints a one-time invitation link (ADR-020)
python -m app.cli bootstrap-admin --org-name "Acme" --email admin@acme.test --name "Ada"

# AI evaluation (opt-in, never run by pytest; docs/TESTING_EVALUATION.md §3)
python -m evals.receipt_extraction --provider oracle      # harness self-check, free
python -m evals.receipt_extraction --provider anthropic   # PAID real-model run; needs ANTHROPIC_API_KEY
python -m evals.receipt_extraction --provider ollama      # local model (OLLAMA_MODEL), free; needs Ollama running

# accounting connectors, live and opt-in (ADR-017; never run by pytest or CI by default)
QBO_LIVE=1 pytest -m quickbooks_live                      # QuickBooks sandbox; QBO_* in .env
docker compose -f docker/erpnext/compose.yml up -d        # local ERPNext v16 on localhost:18080 (Administrator/admin); ~3 GB RAM
python docker/erpnext/bootstrap.py                        # company, liability account, API key -> var/erpnext/credentials.json
ERPNEXT_LIVE=1 pytest -m erpnext_live

# S3 storage, live and opt-in (ADR-022): local S3-compatible server (SeaweedFS) on localhost:58333
docker compose --profile s3 up -d
S3_LIVE=1 pytest -m s3_live

# web UI (Node >= 22.12; web/)
cd web && npm ci                  # install (pinned versions, package-lock.json)
npm run dev                       # http://127.0.0.1:5173, proxies /api to uvicorn on :8000
npm run typecheck && npm test     # tsc (app + e2e) and Vitest; CI runs these and the build
npx vite build                    # production bundle in web/dist
npx playwright install chromium   # once, for the e2e test
npm run e2e                       # opt-in; needs API + `AI_PROVIDER=mock python -m app.worker` + npm run dev

# production (docs/DEPLOYMENT.md; ADR-021). Verified 2026-10-14 against a local copy with DOMAIN=localhost
docker compose -f docker-compose.prod.yml up -d --build --wait     # needs a production .env (deploy/production.env.example)
docker compose -f docker-compose.prod.yml exec api python -m app.cli bootstrap-admin --org-name ... --email ... --name ...
bash deploy/backup.sh                                              # dump + QuickBooks token (receipts are in S3); BACKUP_DIR, BACKUP_S3_URI
bash deploy/restore.sh <expense-*.dump> <files-*.tar.gz>           # replaces DB and files (RESTORE_CONFIRM=yes skips the prompt)

# tests
pytest                                              # Postgres tests auto-skip if DB is down
REQUIRE_POSTGRES=1 pytest                           # fail instead of skip (CI sets this)
pytest -m "not postgres"                            # no-database subset
pytest tests/unit                                   # one layer
pytest tests/integration/test_health.py::test_health_returns_ok_without_database   # single test
pytest -k request_id                                # by keyword

# lint / format / types (CI runs all of these)
ruff check .
ruff format --check .                               # also checks Python snippets in docs/*.md
mypy app tests migrations evals
```

Test database rules (`tests/conftest.py`):
- Tests that need Postgres carry `@pytest.mark.postgres` and use `api_client` (full app with the `DEV_AUTH_TOKENS` identities) or `db_engine`. Both run on a migrated database truncated before each test, with storage in `tmp_path`.
- AI tests use `tests/fixtures/ai.py`: `ScriptedProvider` plays back outputs or exceptions, and `valid_output(**overrides)` builds schema-valid model output. `ScriptedCategorizationProvider` does the same for categorization (`category_output(...)`); a callable step runs mid-call, which is how tests simulate an edit while the model works. Draft, assessment and report tests drive the API and the runners through `Harness` / `AssessmentHarness` / `ClaimHarness` (`report()`, `add()`, `submit_report()`; `submit(draft)` wraps a draft in a new one-expense report) (`tests/fixtures/drafts.py`; `extract(file_variant=...)` uploads byte-identical files). Worker tests (`tests/integration/test_extraction_worker.py`) inject a `FakeClock` to drive backoff and lease expiry.
- Test identities (`EMPLOYEE_A`, `FINANCE_A`, `ADMIN_A`, `APPROVER_ONLY_A`, `APPROVER_A2`, `APPROVER_FINANCE_A`, `EMPLOYEE_B`, `ADMIN_B`, …) cover two organizations. Use `.headers` for API calls and `.principal` for service calls. Synthetic receipt bytes come from `tests/fixtures/receipt_files.py`; never commit real receipts.
- The fixture reads only `TEST_DATABASE_URL` (default `expense_test` on 55432) and never `DATABASE_URL`, because the migration test downgrades to base. It refuses any database whose name doesn't end in `_test`.

Do not claim a new command works until its configuration exists and it has been run.

## Definition of Done
A feature is done when:
- Acceptance criteria are implemented.
- Relevant tests pass.
- Failure cases are handled.
- Authorization/privacy implications are addressed.
- Audit events exist for consequential state changes.
- API/schema/docs are updated if changed.
- No secrets or sensitive test data are committed.

## Documentation
These are deliberately not auto-imported, to keep session context small. Read the ones relevant to the task:
- `docs/REQUIREMENTS.md` — functional/non-functional requirements (FR-xxx, NFR-xxx).
- `docs/ARCHITECTURE.md` — components, processing flows, state machine, failure strategy.
- `docs/DESIGN.md` — pipeline steps, decision pseudo-logic, prompt rules, error taxonomy.
- `docs/DATA_MODEL.md` — entities, fields, indexes, uniqueness constraints.
- `docs/API_SPEC.md` — REST contract and error shape.
- `docs/SECURITY.md` — threat model, roles, logging rules.
- `docs/TESTING_EVALUATION.md` — test pyramid, AI eval metrics, CI gates.
- `docs/ROADMAP.md` — phases and exit criteria.
- `docs/DEPLOYMENT.md` — single-server production runbook (AWS, Compose, TLS, backups, restore).
- `docs/DECISIONS.md` — ADR log (append-only).
