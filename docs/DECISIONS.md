# Architecture Decision Log

Use this file for concise ADR-style records. Do not rewrite past decisions silently; append superseding decisions.

---

## ADR-001 — Start as a Modular Monolith
**Status:** Accepted

**Context:** The product is an MVP with a tightly connected expense workflow and small initial team.

**Decision:** Use one deployable application/codebase with clear domain/application/adapter modules.

**Why:** Lower operational complexity, easier transactions, faster iteration. Module boundaries preserve future extraction options.

**Consequences:** Do not introduce microservices without measurable scaling, isolation, or team-ownership need.

---

## ADR-002 — Explicit Workflow Before General Agent Framework
**Status:** Accepted

**Context:** Expense processing is a controlled financial workflow. Most steps and allowed actions are known.

**Decision:** Implement an explicit orchestrator/state machine in application code first. Use LLMs for bounded cognitive tasks. Consider LangGraph only for demonstrated needs such as resumability/checkpointing or complex branching.

**Why:** Easier audit, testing, failure handling, and authority control.

**Consequences:** Avoid open-ended autonomous loops for financial state changes.

---

## ADR-003 — Claude Default, Provider-Neutral Domain
**Status:** Accepted

**Context:** Development is being performed with Claude Code and Claude is the preferred initial runtime model.

**Decision:** Implement Claude through an `AIProvider` adapter. Domain/application services do not import provider SDK types.

**Why:** Allows model upgrades, fallback, testing with mocks, and future vendor choice.

---

## ADR-004 — Structured Policy Engine Instead of RAG for MVP
**Status:** Accepted

**Context:** Initial expense policies consist mainly of deterministic thresholds and constraints.

**Decision:** Store policies as versioned structured rules. Do not use a vector database/RAG as the source of truth for enforcement.

**Why:** Deterministic, testable, explainable, and safer for financial controls.

**Consequences:** A future AI assistant may help translate prose into draft rules, but rules require validation and activation.

---

## ADR-005 — No Autonomous Payments in MVP
**Status:** Accepted

**Context:** Payment execution is high consequence and requires additional controls/compliance/integration design.

**Decision:** The MVP ends at approved claim export/accounting integration. It does not move money.

**Why:** Reduce financial/security risk while validating product value.

---

## ADR-006 — Synchronous SQLAlchemy with psycopg 3; application factory
**Status:** Accepted (2026-10-10)

**Context:** Phase 0 needs a persistence and app-wiring baseline. The design shows `async` AI/adapter protocols, but MVP database work is short CRUD transactions.

**Decision:**
- SQLAlchemy 2.x in synchronous mode with the psycopg 3 driver (`postgresql+psycopg://`). FastAPI runs sync endpoints/dependencies in its threadpool; AI provider and integration adapters can still be `async`.
- The application is built by `create_app(settings)`. Settings, engine and session factory are held on `app.state`, not module globals. Uvicorn runs with `--factory`.
- Engines set a bounded `connect_timeout` (`DATABASE_CONNECT_TIMEOUT_SECONDS`, default 5) so a half-open database endpoint cannot hang requests or the readiness probe.

**Why:** Sync sessions keep Alembic, repositories and tests simple and avoid async-session pitfalls (lazy loading, event-loop-bound connections). The factory gives tests isolated apps with their own settings and keeps importing the app free of side effects. psycopg 3 supports async if we migrate later.

**Consequences:** Revisit async SQLAlchemy only if profiling shows threadpool saturation under expected load. Code must not call blocking DB work from inside `async def` endpoints.

---

## ADR-007 — Development bearer-token authentication stub
**Status:** Accepted (2026-10-11)

**Context:** Phase 1 needs authenticated, organization-scoped endpoints and authorization tests, but the production identity provider is an open product decision (REQUIREMENTS §6). SECURITY.md §3 allows a development stub behind a clear interface.

**Decision:** Define an `Authenticator` protocol (`token -> Principal | None`) and implement `DevTokenAuthenticator` from a static `DEV_AUTH_TOKENS` map of token to `{user_id, organization_id, roles}`. Configuration validation refuses dev tokens when `APP_ENV=production`. User and organization IDs are not yet foreign keys, since no `users` or `organizations` tables exist.

**Why:** It unblocks role- and tenant-aware endpoints now, with real authorization tests. Routes and services depend only on `Principal`, so swapping in OIDC replaces one object in `create_app`.

**Consequences:** Production can't run until an OIDC `Authenticator` exists, which is deliberate (fail closed). When `users` and `organizations` tables land, add FKs and map the identity provider's subject to `users.external_subject_id`.

---

## ADR-008 — Receipt intake: idempotency, exact-duplicate flagging, write ordering
**Status:** Accepted (2026-10-11)

**Context:** FR-001 and FR-005, plus the Phase 1 exit criteria: retried uploads must not create duplicates, exact duplicates must be detectable, and a stored receipt must never lose its artifact or audit record.

**Decision:**
- `Idempotency-Key` is optional and scoped per `(organization, user)`. It is stored on `receipts` with a unique constraint rather than in a separate table. Same key and same bytes (by SHA-256) replay the original response; same key and different bytes return `409`. If concurrent requests race, the loser hits the unique constraint, rolls back, deletes its artifact and returns the winner's result.
- An exact SHA-256 match within the organization is **flagged** (`exact_duplicate_detected`; IDs in the audit event), **not rejected**. Only earlier receipts count, so a receipt's flag never changes and replays stay identical.
- Write order: write the artifact to write-once storage first, then commit the receipt, processing job and `RECEIPT_UPLOADED` audit event in one transaction. If the transaction fails, the artifact is deleted (best effort, logged).
- Audit immutability is enforced by a database trigger as well as by the code.

**Why:** Duplicates are legitimate to submit (a colleague with the same group receipt) and must go to review, never be silently discarded (ARCHITECTURE §11). With storage written first, a committed receipt always has its artifact; the opposite failure, an orphaned object with no row, is harmless and can be swept up later.

**Consequences:** Phase 4's duplicate engine should consume these flags and the hash index rather than re-hashing. A cleanup job for orphaned objects is a TODO before production.

---

## ADR-009 — AI extraction boundary: sync provider port, structured outputs, strict validation
**Status:** Accepted (2026-10-12). Refines the `async` sketch in DESIGN.md §10.

**Context:** Phase 2 turns a stored receipt into structured fields. Model output is untrusted (prompt injection via receipt text, malformed or truncated output), money must stay exact, and the domain must not depend on a vendor SDK (ADR-003).

**Decision:**
- `ReceiptExtractionProvider` (`app/ai/providers/base.py`) is a **synchronous** port that returns the model's raw JSON text plus call metadata (provider, model, latency, tokens, request ID). It runs in the worker, which uses sync SQLAlchemy (ADR-006); an async port would buy nothing there. Only `app/ai/providers/` imports `anthropic`.
- `ClaudeReceiptProvider` sends the receipt as a base64 `document` (PDF) or `image` block plus a fixed instruction, and constrains output with structured outputs (`output_config.format` = JSON schema derived from the Pydantic model). No employee, organization or policy context is sent. Anything but `stop_reason == "end_turn"` (truncation, refusal) is invalid output. SDK errors map to `AIProviderUnavailable` (network, timeout, 408/409/429/5xx: retryable) or `AIProviderError` (other 4xx: not retryable). Images over the API's 5 MB base64 limit fail before any call.
- `ReceiptExtractor` is the single place output is validated: `ReceiptExtractionOutput.model_validate_json` in **strict** mode. Every key is required (absence must be an explicit `null`), unknown keys are rejected, amounts must be decimal strings (JSON numbers would pass through binary floats), currencies must be ISO-4217, dates ISO `YYYY-MM-DD`, confidences 0–1, strings length-bounded. Failures raise `AIOutputInvalid` whose details name fields, never values.
- Card numbers are redacted **during validation** (`payment_hint` keeps at most the last four digits; 13–19 digit runs in free text are masked), so no validated object ever holds an unmasked PAN. `receipt_number` is not redacted because it is a duplicate-detection signal.
- Deterministic assessment (`assess_extraction`) runs after validation: missing required fields (merchant, date, total), confidence below `min_confidence` (0.85, uncalibrated; a missing confidence counts as low), non-positive total, negative or other-currency tax/tip, tax + tip exceeding the total, future or pre-2000 dates. Any issue means `NEEDS_REVIEW`; nothing is repaired. The rules are versioned (`extraction-validation-v1`) and the version is stored with each extraction.
- The prompt is versioned (`receipt-extraction-v1`). A unit test pins a SHA-256 fingerprint of system prompt, instruction and schema, so any change forces a version bump and an evaluation run.
- `AI_PROVIDER=mock` (the default) returns a fixed synthetic extraction labelled provider `mock`, for offline development. Settings refuse it when `APP_ENV=production`. Default model: `claude-opus-5-5` (`ANTHROPIC_MODEL`).

**Why:** Constrained decoding makes valid output likely; strict validation makes invalid output harmless. Keeping the provider dumb and validation central means a new provider can't weaken the guarantees. Prompt-injection defense is structural (schema + deterministic checks), not reliant on the prompt.

**Consequences:** Real-model accuracy is measured only by the opt-in evaluation (`python -m evals.receipt_extraction`), never by `pytest`. The confidence threshold must be calibrated against evaluation and pilot data before it gates any automation. PDF page limits remain a TODO; the API rejects oversized PDFs as a non-retryable error.

---

## ADR-010 — Extraction worker on the processing_jobs table
**Status:** Accepted (2026-10-12)

**Context:** Upload creates a `PENDING` `RECEIPT_EXTRACTION` job (ADR-008). Extraction is slow (seconds to minutes), can fail transiently, and must never produce two extractions for one attempt or leave partial state (NFR-003, ARCHITECTURE §8, §11).

**Decision:**
- A separate process, `python -m app.worker` (`--once` drains due jobs and exits), polls `processing_jobs`. No broker: PostgreSQL row locks are the queue.
- Claim: `SELECT … FOR UPDATE SKIP LOCKED` on the oldest job that is `PENDING`/`RETRY_WAIT` and due, or `RUNNING` with `locked_at` older than `EXTRACTION_LEASE_SECONDS` (its worker died). Set `RUNNING`, `attempt_count += 1`, `locked_at = now`, and commit before calling the provider, so no transaction is held open across the slow call.
- Finish: re-lock the job only if it is still `RUNNING` **with the same `attempt_count`**. `attempt_count` is the fencing token: a worker whose lease expired and was superseded finds no row and discards its result (`LEASE_LOST`). On success, insert the `receipt_extractions` row, the `RECEIPT_EXTRACTED` audit event (actor `AI`) and set `SUCCEEDED`, all in one transaction.
- Failures: retryable codes (`AI_PROVIDER_UNAVAILABLE`, `AI_OUTPUT_INVALID`, `STORAGE_UNAVAILABLE`, `INTERNAL_ERROR`) go to `RETRY_WAIT` with exponential backoff (`EXTRACTION_RETRY_BASE_SECONDS` × 2^(attempt−1), capped at 1 h) until `EXTRACTION_MAX_ATTEMPTS`; then `FAILED`. Non-retryable codes (`AI_PROVIDER_ERROR`, `RECEIPT_NOT_PROCESSABLE`, `RECEIPT_ARTIFACT_MISSING`, `RECEIPT_INTEGRITY_MISMATCH`) fail immediately. A lease that expires on the final attempt fails with `LEASE_EXPIRED`. Every terminal failure writes a `RECEIPT_EXTRACTION_FAILED` audit event (actor `SYSTEM`).
- Before extracting, the worker re-hashes the stored artifact and refuses to extract bytes that don't match the receipt's SHA-256.
- Settings validation requires the lease to exceed the worst-case provider call (`ANTHROPIC_TIMEOUT_SECONDS` × (`ANTHROPIC_MAX_RETRIES` + 1)), so a healthy slow call is never reclaimed mid-flight.
- `receipt_extractions` rows are immutable (database trigger, as for `audit_events`). Only the worker holds the provider API key; the API process never builds a provider.

**Why:** A durable job table was already the stated plan (ARCHITECTURE §8) and needs no new infrastructure. Committing the claim before the call keeps lock and connection time short, and the attempt-number fence makes "at most one extraction per attempt" hold even with hung workers.

**Consequences:** The queue queries are the only repository queries not scoped to one organization (the worker serves all tenants; each job carries its `organization_id`). There is no API to retry a `FAILED` job yet (`POST /receipts/{id}/process` is still design only). Polling adds up to `WORKER_POLL_INTERVAL_SECONDS` latency; revisit with `LISTEN/NOTIFY` only if that matters.

---

## ADR-012 — Default extraction model: Claude Haiku 5.5
**Status:** Accepted (2026-10-12). Supersedes the default model named in ADR-009.

**Context:** ADR-009 defaulted to `claude-opus-5-5`, the most capable model. Per-receipt cost matters for an expense product, and extraction from a single receipt is a bounded task.

**Decision:** Default `ANTHROPIC_MODEL` to `claude-haiku-5-5`. On the `receipts-v1` evaluation it matched Opus on every gated metric (0.963 primary-field accuracy on clean receipts, 75/78 fields, 0 wrong or hallucinated, same adversarial pass rate) at a much lower per-token price. Its review rate was slightly higher (4 vs 3 of 13), from a lower confidence on an ambiguous date that it still read correctly. Opus remains one setting away.

**Consequences:** Regressions are measured against `evals/baselines/receipt-extraction-v1.claude-haiku-5-5.json`. Thirteen synthetic receipts can't show subtle quality gaps; re-evaluate before production on a larger, permissioned set, and compare human-override rates by model in the pilot (TESTING_EVALUATION §10).

---

## ADR-011 — Optional local extraction provider via Ollama
**Status:** Accepted (2026-10-12)

**Context:** API cost per receipt was a concern, and some deployments may prefer that receipts never leave their own machines. The request was for Llama 3.2 Vision 11B, run locally for free.

**Decision:**
- Add `OllamaReceiptProvider` (`AI_PROVIDER=ollama`) behind the existing provider port. It calls Ollama's `/api/chat` with `format` set to the extraction JSON schema, `temperature` 0, a fixed context and an output cap. Output goes through the same strict validation, redaction and assessment as Claude's (ADR-009). Ollama is allowed in production; the mock provider still is not.
- Local vision models take one image and no PDFs. Single-page PDFs are rendered to a bounded PNG with PDFium (`pypdfium2`, at most 1120 × 2240 px, never more than 3× upscale). Multi-page PDFs fail as `RECEIPT_NOT_PROCESSABLE` rather than being silently truncated to page one.
- Default model `qwen2.5vl:7b`. `llama3.2-vision:11b` does not load on Ollama 0.40.3 ("unknown model architecture: 'mllama'"; ollama/ollama#16547).
- Lease validation uses the selected provider's worst-case call: `OLLAMA_TIMEOUT_SECONDS` (default 300, no client retries) for Ollama.

**Evidence (receipts-v1, 2026-10-12):** `qwen2.5vl:7b` scored 0.630 primary-field accuracy on clean receipts versus 0.963 for Claude Haiku/Opus, extracted the total on 1 of 13 receipts, produced 3 wrong or invented values, and sent 12 of 13 receipts to review. The model reads amounts correctly when asked in plain text; under schema-constrained decoding it returns null for most amounts, and a forced amount came back corrupted (`"{48.27}"`). Ollama's generic JSON mode was worse: invented keys and comma decimals failed strict validation on 12 of 13 receipts. Validation was not relaxed to accommodate it.

**Why:** The provider port makes a local model a configuration choice, with no change to validation or the domain. Keeping it, despite the weak results, gives a zero-cost and fully local fallback, and a ready path to evaluate better local models as they appear.

**Consequences:** Not recommended as the primary provider: at a 92% review rate it saves little work. Re-run `python -m evals.receipt_extraction --provider ollama` with `OLLAMA_MODEL=<model>` before considering any local model. The worker now parses untrusted PDFs with PDFium (SECURITY.md).

---

## ADR-013 — Expense drafts, deterministic-first categorization, field provenance
**Status:** Accepted (2026-10-12)

**Context:** Phase 3 turns a validated extraction into an employee-reviewable expense draft with a category (FR-003, FR-004). The roadmap names the pieces (categories, draft lifecycle, merchant mapping, AI fallback, employee corrections, re-evaluation on material change) but not their behaviour. Constraints: the model must not invent categories (DESIGN §2 Step 4), extraction evidence is immutable (ADR-009), user changes must be reconstructable (NFR-005), and categories will feed policy limits in Phase 4.

**Decision:**
- **Draft creation.** The extraction worker creates one draft per receipt (`UNIQUE receipt_id`) in the same transaction as the extraction, owned by the receipt's uploader and prefilled with merchant, date and total. A later re-extraction never replaces an existing draft. `GET /receipts/{id}` returns `expense_draft_id`.
- **Field provenance.** Merchant, date and amount each carry a source, `EXTRACTION` or `EMPLOYEE`; the category carries `MERCHANT_MAPPING`, `AI` or `EMPLOYEE`. Extraction warnings that need a human (`LOW_CONFIDENCE`, `CURRENCY_MISMATCH`, `AMOUNTS_EXCEED_TOTAL`, `NEGATIVE_AMOUNT`) stay on the draft until the employee confirms or corrects that field; sending the unchanged value counts as confirmation. Value checks (required fields, positive amount, date bounds) are re-run on current values regardless of source. Tax and tip warnings attach to the amount.
- **Lifecycle.** `NEEDS_INFO` while any issue remains, else `READY`; both editable. Required: merchant, date, amount, category, business purpose (`expense-draft-validation-v1`). Submission states come in Phase 5.
- **Revisions.** Every change bumps `version` and appends an immutable full snapshot to `expense_draft_revisions` (actor, changed field names). Audit events carry field names, versions and codes, never values. A PATCH that changes nothing writes nothing, so a retry is a no-op.
- **Categories** are per organization, managed by `ADMIN`, deactivated rather than deleted, with immutable codes (`^[A-Z][A-Z0-9_]{1,31}$`).
- **Categorization order.** (1) A merchant mapping, an exact match on the normalized merchant name (NFKC, case-folded, punctuation collapsed; no fuzzy matching), sets the category with no model call. (2) Otherwise, if the organization has active categories, an `EXPENSE_CATEGORIZATION` job asks the AI. The model receives only the merchant, the line-item descriptions and the category list (no amount, employee or organization data), JSON-encoded with `<`/`>` escaped inside fixed delimiters. Structured output restricts `category_code` to the offered codes (enum), and the categorizer rejects any other code as `AI_OUTPUT_INVALID`.
- **Applying a recommendation.** Every result is stored as an immutable `category_recommendations` row (source, confidence, short redacted rationale, model and prompt version). An AI recommendation fills in the category only at confidence ≥ 0.85 (`categorization-v1`, uncalibrated) and only if the draft has no category; it never replaces a mapping or the employee's choice.
- **Re-evaluation.** Changing the merchant clears a system-set category, re-applies mappings, or re-arms the AI job. Re-arming resets `attempt_count` and sets `processing_jobs.entity_version` to the new draft version. The fence is (`attempt_count`, `entity_version`), so a worker still running the old version cannot finish. An employee-set category is kept. Policy and decision invalidation will hang off `version` and the material-field set in Phase 4.
- **Access.** Draft reads follow receipt reads. Only the owning employee edits: other same-organization readers get `403`, everyone else `404`. Categories are readable by the whole organization; mappings by admin, finance and audit.
- Prompt `expense-categorization-v1` is fingerprint-pinned like the extraction prompt. The mock provider recommends the first offered category at confidence 0.5, so it is shown but never applied.

**Why:** Deterministic rules first keeps the common case free, fast and explainable; the AI only covers the long tail, and only within the configured list. Storing provenance per field, instead of overwriting, keeps the model's doubts visible until a person resolves them, and keeps "what the model said" separate from "what the employee asserted". Snapshots plus immutable recommendations reconstruct every version (NFR-005).

**Consequences:**
- Categorization accuracy is not yet measured. Add a categorization evaluation set (TESTING_EVALUATION §5) before relying on AI-applied categories or calibrating the 0.85 threshold.
- A category affects policy limits, so a receipt that talks the model into a cheaper-looking category is a risk. Phase 4 must treat `category_source = AI` as unconfirmed evidence (for example, review when the AI category differs from a merchant mapping or when policy outcomes depend on it).
- Drafts are only created for extractions made after migration 0004; older extractions have none (no backfill).
- Deactivating a category doesn't touch drafts already using it; submission (Phase 5) must re-check.
- There is no draft list endpoint yet; clients find a draft through its receipt.

---

## ADR-014 — Structured policy sets, multi-signal duplicate detection, deterministic decision
**Status:** Accepted (2026-10-13)

**Context:** Phase 4 needs versioned policy rules (FR-006), duplicate detection that uses more than one signal and no LLM judgment (FR-005), and one decision per expense (FR-007). Exit criteria: boundary tests on every configured threshold, and no way for the LLM to override a policy failure. Claims don't exist until Phase 5, and ADR-013 left a risk open: AI-chosen categories can be steered by receipt text.

**Decision:**
- **Policy sets** are organization data, not environment configuration. `POST /policy-sets` creates a complete set (1–100 rules) as a new `DRAFT` version of its name; sets and rules are never edited (triggers). Activation is explicit, admin-only, audited and idempotent; it retires the previous `ACTIVE` set in the same transaction (one active set per organization, partial unique index; policy administration serialized per organization with an advisory lock). A `RETIRED` set can be re-activated to roll back. Activation (and `POST /validate`) rejects rules that reference category codes the organization doesn't have.
- **Rule types** (strict Pydantic schemas; unknown keys and types are rejected, nothing from configuration is executed): `CATEGORY_AMOUNT_LIMIT` (per-currency limit, `WARN` or `FAIL`, optional approver), `DISALLOWED_CATEGORY` (`FAIL`), `EXPENSE_AGE_LIMIT` (days, `WARN` or `FAIL`), `WEEKEND_OR_HOLIDAY` (configurable weekend days and holiday dates, `WARN` only), `APPROVAL_THRESHOLD` (per-currency, `MANAGER` or `FINANCE`, optionally per category). Limits are inclusive (strictly greater triggers); age exactly at the limit passes. Amounts are decimal strings, never JSON numbers.
- **Fail safe.** A rule that lacks an input it needs (amount, category, date), or sees a currency it has no limit for, returns `WARN` (and keeps its approver), never `PASS`. There is no currency conversion.
- **Not built:** receipt-required (every draft has a receipt today) and alcohol/entertainment flags (need reliable line-item classification). Per-category required fields stay in draft validation.
- **Duplicates** are earlier drafts in the same organization (created before the subject, so the first copy stays clean). Signals: same receipt file (SHA-256), same receipt number (normalized), same employee, same merchant (normalized key, no fuzzy matching), same amount and currency, same date or within 3 days (`duplicate-detection-v1`). Strength: `DEFINITIVE` = same file; `HIGH` = receipt number + merchant, or employee + merchant + amount + same date; `MEDIUM` = merchant + amount within the window, by anyone (a shared bill claimed twice). Anything less is not a match. A finding shows the other draft's ID only to callers allowed to read that draft.
- **Decision** (`decision-v1`) takes only deterministic facts: draft status, category source and active flag, the policy evaluation, the duplicate matches. `REJECT_RECOMMENDATION` on any `FAIL` or a `DEFINITIVE` duplicate. Otherwise `REVIEW` for any of: incomplete draft, no active policy, policy `WARN`, approval required, possible duplicate, **AI-sourced category** (ADR-013's open risk: the employee or a mapping must confirm it), deactivated category. Otherwise `AUTO_PROCESS`. All applicable reasons are recorded, not just the first.
- **Assessments** (`POST /expense-drafts/{id}/assessments`) are synchronous and make no model call. Each run appends an immutable record with its rule results and duplicate findings, naming the draft version, policy set, evaluation date (UTC) and configuration versions; `GET .../assessment` returns the latest with `stale` set when the draft or the active set has changed since. The owner, finance and admin can assess; auditors read. Audit events carry codes and IDs, never amounts or merchant names.

**Why:** Structured, immutable policy versions make every result traceable to the exact rules used. Evaluating every rule (no short-circuit) and recording all reasons gives reviewers the full picture. Keeping model output out of the decision's inputs is what makes "the LLM can't override a FAIL" structural rather than a prompt instruction.

**Consequences:**
- `AUTO_PROCESS` is only a recommendation; Phase 5 decides what it permits (REQUIREMENTS §6 leaves auto-approval open). Submission must run a fresh assessment rather than trust a stale one.
- Without currency conversion, organizations need a limit for each currency they accept, or those expenses always go to review.
- Duplicate candidates are prefiltered in SQL by file hash, raw receipt number, or exact amount; a receipt number formatted differently with a different amount is missed. Precision/recall are unmeasured until a duplicate evaluation set exists.
- Dismissing or confirming a duplicate, and comparing against claims rather than drafts, arrive with Phase 5.
- The evaluation date is UTC, so an age limit can be off by one day for employees far from UTC.

---

## ADR-015 — Claims, deterministic approval routing, outbox notifications
**Status:** Accepted (2026-10-13)

**Context:** Phase 5 completes the controlled workflow: submission, approval routing, an approver inbox, approve/reject/request-info, immutable action history, and a notification interface (FR-008, FR-009, FR-012). There are no users or employee-profile tables yet, so nothing says who an employee's manager is. Whether any claim may be auto-approved is an open product decision (REQUIREMENTS §6).

**Decision:**
- **Submission** (`POST /expense-drafts/{id}/submit`, owner only) requires a `READY` draft and an assigned approver. In one transaction it runs a fresh assessment (ADR-014), copies the draft's values into the claim, opens the first approval step, and writes audit events and a notification. One claim per draft (`UNIQUE draft_id`). Submitting a pending or decided claim again returns it unchanged (`200`), so retries are safe.
- **Lifecycle.** `PENDING_APPROVAL` → `APPROVED` (last step approves), `REJECTED` (any step rejects; final), or `NEEDS_INFO` (an approver asks a question). The draft is locked (`409 DRAFT_LOCKED`) except before submission and in `NEEDS_INFO`. Resubmitting runs a new assessment, increments `submission_number` and starts the approval chain again from step 1. Transitions are validated in code (`app/domain/expenses/claims.py`).
- **Routing** (`approval-routing-v1`). Every claim needs the employee's assigned approver (`MANAGER`). A `FINANCE` step follows when a policy rule requires finance approval, or the assessment recommends rejection. **No claim is auto-approved**: `AUTO_PROCESS` only tells the approver that the checks found nothing. Steps open one at a time (at most one `PENDING` per claim, partial unique index). Finance steps go to the `FINANCE` role pool.
- **Approver assignments** (`PUT /approver-assignments/{employee_user_id}`, admin only) stand in for employee profiles. Self-assignment is refused. Changing an approver moves the employee's open manager steps to the new approver (the old step is `CANCELLED`), so claims don't wait on someone who left. Department-based routing is not built.
- **Approval authority** comes from the step's assignment plus the caller's role from the identity provider. A manager step needs the assigned user and the `APPROVER` role; a finance step needs `FINANCE`. `ADMIN` alone grants none. Nobody acts on their own claim (their own claims never appear in their inbox), and one person can't fill two steps of the same submission. Unauthorized callers who can see the claim get `403`, others `404`.
- **Actions** are immutable `approval_actions` rows (actor, action, rejection `reason_code`, comment or question with card numbers masked). Repeating the action that closed a step returns the claim (`200`); any other action on a closed step is `409 INVALID_STATE_TRANSITION`. Audit events record IDs and codes, never comments or amounts.
- **Visibility.** Claims are visible to the owner, `FINANCE`/`ADMIN`/`AUDITOR`, and anyone a step was ever assigned to. Approvers see the evidence through `GET /claims/{id}/assessment`, since they can't read drafts. The full audit history (`GET /claims/{id}/audit-events`: claim, draft and receipt events) is for `FINANCE`/`ADMIN`/`AUDITOR`.
- **Notifications** go to `notification_outbox` in the same transaction as the change. The worker delivers them through a `Notifier` port, holding the row lock (`SKIP LOCKED`), with bounded exponential retries; delivery is at least once. A notification holds IDs only. The only adapter, `LogNotifier`, logs the event, recipient and claim ID.
- **Lock order:** draft → approver assignment → claim → approval request, in submission, approval and reassignment.

**Why:** Keeping a human approval on every claim is the conservative default while the override rate is unknown (REQUIREMENTS §5). Authority taken from server-side assignments plus identity-provider roles, never from payloads, addresses the approval-escalation threat (SECURITY §2). The outbox makes notifications consistent with the state they describe, without a message broker.

**Consequences:**
- Assignments must exist before employees can submit (`422 APPROVER_NOT_CONFIGURED`). Removing one leaves open steps where they are.
- An assigned approver without the `APPROVER` role can't act, and the API can't detect this; their steps wait until an admin reassigns.
- Approvers can't download the receipt yet; receipt and extraction endpoints still follow draft visibility.
- Approved claims stop at `APPROVED`; export (`EXPORT_PENDING`…) is Phase 6.
- Auto-approval, department rules, delegation and escalation timeouts are not built.

---

## ADR-016 — Vendor-neutral claim export with idempotent, fenced export jobs
**Status:** Accepted (2026-10-13)

**Context:** Phase 6 exports approved claims to an accounting/ERP system without coupling the domain to a vendor (FR-011): an adapter interface, a mock adapter, a retryable export job, idempotency and external references. The first real connector (ERPNext/Frappe or QuickBooks Online) is an open product decision (REQUIREMENTS §6) and needs a target account to test against.

**Decision:**
- **Port.** `ExpenseExportAdapter.export_claim(ApprovedExpenseClaim) -> ExportResult` (`app/integrations/accounting/`), synchronous like the AI providers. The canonical claim carries the claim's copied values, the category code and name, the receipt ID and hash, the approval time and an idempotency key. Vendor fields stay out of the domain: per-category account mappings live in `expense_categories.external_mapping_json` and pass through untouched. Errors: `ExportUnavailable` (retried) and `ExportRejected` (not retried), each with a stable code.
- **Idempotency.** Key `expense-claim:{claim_id}`, sent on every attempt; `export_jobs` is unique on (organization, adapter, key), so a claim is exported to each target at most once. Adapters must make a repeated key return the existing entry. The mock derives its reference from the key, which models exactly that.
- **Lifecycle.** `APPROVED → EXPORT_PENDING → EXPORTED | EXPORT_FAILED`, and `EXPORT_FAILED → EXPORT_PENDING` on retry. Final approval queues the export in the same transaction when an adapter is configured. `POST /claims/{id}/export` (`FINANCE`/`ADMIN`) queues an `APPROVED` claim (for example one approved while export was off) or re-arms a failed one. Pending or exported claims are returned unchanged (`200`).
- **Runner.** Like extraction (ADR-010): claim one due job with `FOR UPDATE SKIP LOCKED` and a lease, call the adapter outside any transaction, and finish only if the job's `lease_token` is still ours. A lost lease discards the result; the new owner resends with the same key. Exponential backoff up to `EXPORT_MAX_ATTEMPTS`, then `FAILED`. A final failure moves the claim to `EXPORT_FAILED`, writes an audit event and notifies the `FINANCE` pool (`EXPORT_FAILED`). Re-arming a failed job resets its attempt budget; that's safe because a failed job holds no lease.
- **Configuration.** `EXPORT_ADAPTER` is a deployment setting (`none` or `mock`; real adapters add values), read by the API to queue and the worker to run. `mock` is refused in production, as `AI_PROVIDER=mock` is. With `none`, approved claims stay `APPROVED` and the export endpoint returns `409 EXPORT_NOT_CONFIGURED`. A worker runs only jobs for its configured adapter.
- **Access.** Requests: `FINANCE`, `ADMIN`. Export jobs (`GET /export-jobs/{id}`): `FINANCE`, `ADMIN`, `AUDITOR`. The claim's latest export (status, external reference, error code) shows on `GET /claims/{id}` for everyone who can see the claim. The external reference is the target's entry ID and must never be a secret.

**Why:** A stable key plus fencing makes "exactly one entry in the books" depend on the target's deduplication rather than on our process never crashing, which is the only guarantee available across a network boundary. Keeping the mapping in category data and the adapter keeps vendor details out of the domain (DESIGN §11).

**Consequences:**
- No real connector yet. Choosing ERPNext or QuickBooks needs a test instance and credentials (through environment or secret manager, never the repository); its adapter must implement key-based deduplication.
- Changing `EXPORT_ADAPTER` doesn't migrate jobs queued for the previous adapter; they wait for a worker configured for it.
- An approved claim can't be reversed or re-exported after `EXPORTED`; corrections in the target system are manual.
- Same-transaction audit events can share a timestamp, so their order within one transaction isn't guaranteed.

---

## ADR-017 — ERPNext and QuickBooks Online adapters: journal entries, double idempotency
**Status:** Accepted (2026-10-13)

**Context:** ADR-016 left the first real connector open. Both candidates were requested: QuickBooks Online (the user's Intuit developer sandbox) and ERPNext (run locally in Docker). Both must deduplicate by the claim's idempotency key, keep vendor fields out of the domain, and must not imply that anyone was paid (payment execution is outside the MVP).

**Decision:**
- **Document type.** Both adapters post a **journal entry**: debit the category's expense account, credit a configured liability account ("Expense Claims Payable"). That books what the company owes the employee at approval, without touching a bank account. Rejected: QuickBooks *Purchase* (implies payment from a bank or card account) and ERPNext *Expense Claim* (needs the separate HRMS app and an Employee per user). The liability account has no party type, so no employee or vendor master data is needed.
- **Mapping.** Per category in `external_mapping_json`, one section per adapter: `{"quickbooks": {"expense_account_id": "13"}, "erpnext": {"expense_account": "Meals - ED", "cost_center": "..."}}`. Admins set it with `PATCH /expense-categories/{id}` (`external_mapping`: up to 5 adapters × 10 string keys). An unmapped category fails as `*_ACCOUNT_NOT_MAPPED` (not retried) and notifies finance.
- **Idempotency.** QuickBooks: every create sends `requestid` = the first 40 hex characters of SHA-256(key). Intuit counts the limit of 50 *after* URL encoding, and the raw key's colon made it 52 (verified against the sandbox), so the request ID is hex only. Intuit returned the same entry for a repeated `requestid` (verified). The adapter also looks up a `DocNumber` derived from the claim ID (`EC` + 19 hex characters, within the 21-character limit) before creating. ERPNext: the key goes into the Reference Number (`cheque_no`, with `cheque_date`), and the adapter looks for a non-cancelled entry with it before creating; ERPNext has no request-level idempotency.
- **Amounts and currency.** No currency conversion: each adapter reads the company's home currency once and refuses other currencies (`*_CURRENCY_MISMATCH`). ERPNext gets decimal strings. QuickBooks needs JSON numbers, so amounts must be whole cents whose float form reads back exactly (`QBO_AMOUNT_PRECISION` otherwise).
- **QuickBooks auth.** OAuth 2.0 with a refresh token that Intuit may rotate on use. `TokenStore` saves the newest token before it's used; `FileTokenStore` (development) keeps it in `var/qbo/refresh_token`, seeded from `QBO_REFRESH_TOKEN`. Access tokens (about an hour) stay in memory. A 401 refreshes once and retries; `invalid_grant` is `QBO_AUTH_FAILED` (not retried: a person must reconnect the app).
- **Errors.** Timeouts, connection errors, 429 and 5xx are retried (`ExportUnavailable`). Validation faults (QuickBooks `Fault`, Frappe 417), auth failures and 404 are not (`ExportRejected`). Only stable codes are stored (`QBO_FAULT_6000`, `ERPNEXT_HTTP_417`); response bodies can echo document values and are dropped.
- **Verification.** Mocked-HTTP unit tests run by default. Live tests are opt-in (`QBO_LIVE=1 pytest -m quickbooks_live`, `ERPNEXT_LIVE=1 pytest -m erpnext_live`) and passed on 2026-10-13 against the user's QuickBooks sandbox and a local ERPNext v16.51 (`docker/erpnext/compose.yml` plus `bootstrap.py`). Each live test posts one balanced entry, retries, and checks that only one entry exists for the key.

**Why:** A journal entry against a liability is the accounting record of an approved, unpaid reimbursement, and it's the one document both systems support without extra master data. Two idempotency layers (the target's own, where it exists, and a lookup by a reference we control) keep "one claim, one entry" even if a response is lost.

**Consequences:**
- The lookup-then-create in ERPNext leaves a small window: two attempts for the same claim running at the same moment (only possible after a lost lease) could both create. QuickBooks' `requestid` closes it there; for ERPNext, a unique custom field on Reference Number would close it.
- `FileTokenStore` assumes one worker process exports to QuickBooks. Several workers sharing a rotating refresh token need a shared store (secret manager or database with locking).
- Refresh tokens expire after about 100 days without use; exports then fail with `QBO_AUTH_FAILED` until someone reconnects.
- The local ERPNext uses throwaway `Administrator`/`admin` credentials and binds to localhost only; it is for verification, not data.

---

## ADR-018 — Web UI: thin React client, same-origin API, approver evidence access
**Status:** Accepted (2026-10-14)

**Context:** Phase 7 asks for a usable employee and approver experience: login, receipt upload, draft correction, status tracking, an approver inbox with review evidence, and a basic admin policy editor. CLAUDE.md prescribes React + TypeScript + Vite with a minimal component library and business rules on the backend. There is no production identity provider yet (ADR-007), and approvers couldn't read the receipt or extraction they decide on (an open item from ADR-015).

**Decision:**
- **Client.** `web/`: React 19, React Router 7, TypeScript 5.9 (strict), Vite 8, no component library (one stylesheet). It is a thin client: it shows what the API returns and never re-implements a rule. Role-based navigation and hidden buttons are convenience only; every action is still authorized by the API, and the UI shows the API's error message and code.
- **Same origin, no CORS.** In development Vite proxies `/api` to uvicorn; in production a reverse proxy serves `web/dist` and `/api` from one origin. The API has no CORS configuration, so other origins can't call it with a user's token.
- **Login.** Development sign-in only: the bearer token from `DEV_AUTH_TOKENS`, kept in `sessionStorage` (cleared with the tab, never `localStorage`), with quick-pick buttons for the `.env.example` identities in development builds. The token is not a cookie, so there is no CSRF surface. OIDC (authorization code + PKCE) replaces this before production; it needs an identity-provider choice (REQUIREMENTS §6).
- **New endpoints for the UI.** `GET /me` (the caller's ID, organization and roles), `GET /expense-drafts` (own drafts; org-wide readers can see everyone's), `GET /receipts/{id}/content` (the stored file, re-checked against its SHA-256 before serving; `X-Content-Type-Options: nosniff`, `Cache-Control: private, no-store`, a sandboxing CSP and `inline` disposition).
- **Approver evidence.** A user any approval step of a claim was ever assigned to can read that claim's receipt, file, extraction, draft and latest draft assessment, and nothing else of the employee's (DESIGN §5: receipt image, confidence, employee edits). Read access only: editing and assessing stay with the owner, finance and admin.
- **Review screen.** Claimed versus extracted values with confidence, a highlight only where the employee's value differs from the receipt, the category's source, policy rule results with their messages, duplicate findings (another employee's draft ID stays hidden), the approval history with comments, export status, and approve/reject/ask actions shown only to the step's assignee.
- **Receipt display.** Fetched with the bearer token into a blob URL (revoked on unmount): `<img>` for images, `<object>` for PDFs.
- **Tests.** Vitest + Testing Library with `fetch` mocked (`npm test`, in CI). A Playwright end-to-end test (`npm run e2e`, opt-in, against a running stack with `AI_PROVIDER=mock`) drives the whole flow through the browser: admin configuration, upload, draft completion, policy check, submission, manager and finance approval, mock export.

**Why:** A thin client keeps one source of truth for rules and permissions. Same-origin serving removes a whole class of cross-origin mistakes. Giving approvers read access scoped to their own steps is what DESIGN §5 needs, without widening approver access to everything an employee files.

**Consequences:**
- Not production-ready until OIDC login exists. A token in `sessionStorage` is readable by any script on the page, so the UI must stay free of third-party scripts and HTML injection (React escapes by default; `dangerouslySetInnerHTML` is not used).
- Approvers keep read access after they're reassigned, matching ADR-015's claim visibility.
- Admin screens are basic: policies are edited as JSON (validated by the server, with field errors shown), and approver assignments take raw user IDs until a users directory exists.
- No draft or claim search beyond the status filter; no pagination controls in the UI (the first 50–100 rows).

---

## ADR-019 — Expense reports with reimbursement details; a responsive UI
**Status:** Accepted (2026-10-14)

**Context:** After trying the UI, the user asked for three changes. Employees submit an **expense report** holding several expenses, each with its receipt, instead of one receipt at a time. The report says how the employee is reimbursed: **Zelle** (with the Zelle account) or **check** (with the payee and a mailing address), the only two options for now. And the UI must work on phones. The user chose approval on the whole report only; reimbursement details visible to the employee, finance and admin only; existing single-receipt claims converted into one-expense reports; and merging PR #6 first.

**Decision:**
- **Model.** The claim *is* the report: `expense_claims` gains a title, the reimbursement method and details, and the report total, and its per-expense columns move to the new `expense_claim_items` (one row per draft, `UNIQUE draft_id`: an expense is in at most one report). Until submission an item only links the draft; submission copies the draft's values and records the assessment it ran onto the item, so what was approved stays fixed. Migration 0008 turns each existing claim into a one-expense report with its history; their reimbursement method stays empty. The API keeps the name `claims`; the UI says "expense report".
- **Lifecycle.** New status `DRAFT` (being assembled). `DRAFT → PENDING_APPROVAL → …` as before. The employee edits the report (title, reimbursement, add or remove expenses) and its expenses in `DRAFT` and `NEEDS_INFO`; otherwise `409 REPORT_LOCKED` / `DRAFT_LOCKED`. A `DRAFT` report can be deleted, which frees its expenses. `POST /expense-drafts/{id}/submit` is gone: submission is `POST /claims/{id}/submit`.
- **Submission** needs at least one expense (`REPORT_EMPTY`), every expense `READY` (`DRAFT_NOT_READY`, `details.draft_ids`), a reimbursement method (`REIMBURSEMENT_REQUIRED`), one currency (`REPORT_CURRENCY_MIXED`: one accounting entry, no FX) and an assigned approver. It re-assesses every expense, and the report takes the **strictest** decision (`REJECT_RECOMMENDATION` > `REVIEW` > `AUTO_PROCESS`) and the union of required approvals, so one disallowed or over-threshold expense routes the whole report. Approvers approve, reject or ask about the **whole report**; per-expense evidence and assessments stay available (`GET /claims/{id}/items/{draft_id}/assessment`).
- **Reimbursement.** Zelle: an email (lower-cased) or a US mobile number (stored as +1 and ten digits). Check: payee, street, optional line 2, city, two-letter US state (states, DC, territories) and ZIP or ZIP+4. Switching methods drops the other method's details. A validation error names the field and never echoes the value. The details are personal financial data: returned only to the employee, `FINANCE` and `ADMIN` (`details_visible`); approvers and auditors see the method only. They are never written to audit events, notifications or logs, and never sent to the accounting system. Recording them pays no one.
- **Export.** One journal entry per report: a debit line per expense (each with its own category account) and the report total credited to the liability, posted on the approval date. Verified live against the QuickBooks sandbox and the local ERPNext.
- **Lock order** becomes approver assignment → report → drafts (by ID) → approval request → export job.
- **Responsive UI.** Under 640px: a compact header (brand and sign-out on one line, swipeable navigation), list tables shown as labelled cards, 16px inputs (no iOS zoom on focus), 44px touch targets, and a pinned submit bar. The receipt picker lists JPEG explicitly, so iOS converts HEIC photos. The Playwright flow runs on desktop and on a Pixel 7 profile.

**Why:** Reports are how employees think about expenses (a trip, a month). Approving the whole report keeps routing and authority simple, and taking the strictest expense means one problem expense can't slip through on a clean report. Keeping payment details away from approvers and out of audit, logs and the ERP limits who sees personal financial data to the people who pay.

**Consequences:**
- Reimbursement details are stored in plain columns (protected by the database's encryption at rest and by access control, not field encryption); retention for them is still to be decided. Payment itself stays outside the system.
- A rejected report locks its expenses; they can't be moved to another report.
- Reports are single-currency; an employee with expenses in two currencies files two reports.
- Old one-expense reports have no reimbursement method; that matters only if one is reopened by a question, when submission then asks for it.

---

## ADR-020 — Sign-in: passwords, Google and other OIDC providers, cookie sessions
**Status:** Accepted (2026-10-13)

**Context:** Phase 8 needs real sign-in. The user asked for three ways in: a third-party account such as Gmail, a user name and password stored in the application's database, and room for other identity providers later. They chose admin invitations as the only way to get an account, admin-issued password-reset links for now (there is no email channel yet), and building Google against a simulated provider until they create Google OAuth credentials. SECURITY.md §3 said not to store passwords unless explicitly required and reviewed: it is now required, and this ADR is that review.

**Decision:**
- **Users and organizations** become tables (`organizations`, `users`; migration 0009). A user belongs to one organization and holds its roles. Roles are the application's, set by admins; nothing from an identity provider grants a role. Emails are stored trimmed and lower-cased and are unique system-wide, so a password sign-in finds exactly one account. Every organization ID already in use gets an `organizations` row; the other tables' `organization_id` columns get foreign keys later.
- **Accounts exist only by invitation.** An admin invites an email with roles (`POST /users`) and receives a one-time link (7 days) to hand over. The person opens it and sets a password, or signs in with a trusted provider that has verified the same email. `python -m app.cli bootstrap-admin` creates an organization's first admin and prints its invitation link. Admins change roles, disable and re-enable users, and issue reset links (24 hours). An admin can't remove their own admin role or disable themselves, and the last active admin can't be removed by anyone (row locks make this race-free).
- **Passwords:** Argon2id (argon2-cffi defaults, rehash when parameters change), 12 to 128 characters with no composition rules (NIST SP 800-63B), not the email itself, not trivially repetitive. Five wrong passwords lock the account for 15 minutes. Every failure (wrong password, unknown email, locked, not active) gets the same answer and the same hashing work, so responses don't reveal which emails have accounts. Failures on known accounts are audited with a reason code; unknown emails are only counted in the log, without the address.
- **OIDC providers** (`app/security/oidc.py`): authorization code flow with PKCE (S256), `state` and `nonce`, provider-neutral. Google is configured with `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET`; any other provider (Microsoft Entra ID, Okta, Auth0, Keycloak, ...) is added as JSON in `OIDC_PROVIDERS` without code changes. The ID token is validated against the provider's published keys (asymmetric algorithms only), issuer, audience (and `azp` when there are several), expiry and nonce. The discovery document's issuer must equal the configured one. A provider's `trust_email` decides whether its verified email may match an invited or existing user; it is on for Google and off by default for others, whose identities must first be linked from a signed-in account (`intent=link`). After that, sign-in matches on the provider's subject, not the email. An identity belongs to one user, and a user has at most one identity per provider.
- **The OIDC round trip** stores the state digest, nonce and PKCE verifier server-side (`oidc_login_requests`, 10 minutes, single use, marked used before the code is exchanged). The raw state also sits in an HttpOnly cookie, and the callback requires the two to match, so a login started in one browser can't be completed in another (login CSRF). Errors redirect to the UI with a stable `?error=` code, never details.
- **Sessions:** a random 256-bit token in an HttpOnly, SameSite=Lax cookie (`__Host-expense_session`, Secure, whenever `SESSION_COOKIE_SECURE` is on, which production requires), stored as a SHA-256 digest in `user_sessions` and checked on every request. They last at most 12 hours and end after 2 idle hours. Signing out, disabling a user, or a password reset ends sessions immediately; changing a password ends the user's other sessions.
- **CSRF:** a state-changing request that relies on the cookie, and every sign-in POST, must carry `X-CSRF-Protection: 1`. A cross-site form can't add a header, and the API allows no CORS. Bearer-token requests are exempt, because browsers never attach those on their own.
- **One-time links** (`auth_links`: invitation and reset) store only a digest. The token travels after `#` in the URL (`/invite#…`, `/reset#…`), which browsers never send to servers; the UI removes it from the address bar and posts it in a request body. A link works once; a new one replaces the old; setting a password voids every other open link and session.
- **Development tokens stay** (ADR-007) as bearer tokens for development and tests, refused in production as before. `/me` now also returns the account's email, name, organization, sign-in methods and `auth: SESSION | DEV_TOKEN`.
- **Production** requires `SESSION_COOKIE_SECURE=true` and an https `PUBLIC_BASE_URL` (used for redirect URIs and links).
- **UI:** a sign-in page with provider buttons and email/password; invitation and reset pages; My account (sign-in methods, linking a provider, changing a password); and a Users page (admin: invite, roles, disable/enable, invitation and reset links; finance and audit: read-only).

**Why:** Invitation-only accounts mean no strangers sign up and an invitation link proves email ownership, so no verification email is needed yet. Server-side sessions are simple to revoke and keep tokens away from page scripts. One generic OIDC client makes "a provider added later" a configuration change, and refusing email matches from providers that don't verify emails prevents account takeover through a provider that lets anyone claim any address.

**Consequences:**
- There is no self-service "forgot password" and no emailed invitation until an email channel exists. Admins hand links over, so the channel they use matters.
- No multi-factor authentication yet, except what Google and other providers enforce themselves. Lockout is per account (no per-IP limit), so an attacker can lock someone out for 15 minutes at a time; add rate limiting at the proxy.
- Development sessions over plain http rely on browsers allowing Secure cookies on localhost (current Chrome, Edge and Firefox do).
- `PUBLIC_BASE_URL` must match the host the browser uses (localhost and 127.0.0.1 are different sites), and each provider needs `{PUBLIC_BASE_URL}/api/v1/auth/oidc/{name}/callback` registered as a redirect URI.

## ADR-021 — Production deployment on a single server with Docker Compose
**Status:** Accepted (2026-10-14)

**Context:** The application needs a first production home for a pilot. The user asked for a deployment kit for a single AWS server, after comparing it with a managed AWS setup (Fargate, a load balancer, RDS; several times the cost) and with Vercel, which can host the UI but not the long-running worker. There was no Dockerfile, no production compose file, no TLS termination and no backup procedure.

**Decision:**
- **One EC2 instance runs everything with Docker Compose** (`docker-compose.prod.yml`): Caddy, the API, the worker, a one-shot migration service and Postgres 16. One `Dockerfile` builds two images: `app` (Python 3.12 slim, non-root user, the API by default and the worker or `alembic` by command) and `proxy` (Caddy with the built UI). Base images are pinned to exact versions. The images are built on the server from the checked-out commit; there is no registry.
- **Caddy terminates TLS** with an automatically renewed Let's Encrypt certificate, serves the UI and proxies `/api/*`, keeping one origin (ADR-018). It sets HSTS, a strict Content-Security-Policy (scripts, styles and fonts only from the site; receipts from `blob:`), `X-Frame-Options: DENY`, `nosniff` and `Referrer-Policy: no-referrer`, and limits request bodies to 12 MB. Its access log drops the `code` and `state` query parameters and all request and response headers; uvicorn's access log is off, because OAuth callbacks carry the code in the query string.
- **Migrations run before every start:** `migrate` runs `alembic upgrade head`, and the API and worker depend on its successful completion.
- **Least privilege between containers:** only Caddy publishes ports; Postgres and the API are reachable only on the compose network. The API's `ANTHROPIC_API_KEY` is blanked (only the worker calls the model, ADR-009). The QuickBooks token volume is mounted only in the worker.
- **Receipts stay on local disk** (`LocalFileStorage` on a named volume) on an encrypted EBS volume, instead of S3, until the S3 adapter exists. Both the API and the worker mount it.
- **Backups:** `deploy/backup.sh` (nightly from cron) writes a `pg_dump` custom-format dump and an archive of the receipt files and QuickBooks token, owner-only, optionally uploaded to S3 with server-side encryption; daily EBS snapshots are a second copy. `deploy/restore.sh` stops the writers, recreates the database from a dump, replaces the files and restarts (migrations bring an old backup up to date). Both were run against a local copy of the stack, including a full restore.
- **Configuration** comes from `.env` on the server (from `deploy/production.env.example`, mode 600). The compose file fixes the production-only values (`APP_ENV=production`, the database URL built from `POSTGRES_PASSWORD`, `PUBLIC_BASE_URL=https://$DOMAIN`, secure cookies, storage paths), so they can't be set inconsistently.

**Why:** It is the cheapest setup that is still production-shaped (about $30–40 a month, likely covered by nonprofit credits), and it needs no code changes: the API, worker and storage run exactly as they do in development. Compose keeps the topology in one reviewed file, and the existing production checks in `Settings` stop a misconfigured stack from starting.

**Consequences:**
- A single instance and availability zone: an outage lasts until the instance recovers or is rebuilt, and an update restarts the containers briefly. Moving to RDS and Fargate later requires the S3 storage adapter.
- No per-IP rate limiting (stock Caddy lacks it) and no external alerting; `docs/DEPLOYMENT.md` lists both as steps before a public pilot.
- Python dependencies are resolved at build time within the `pyproject.toml` ranges, so two builds of the same commit can differ; a lock file would fix that.
- `docs/DEPLOYMENT.md` is the runbook (AWS resources, setup, backups, restore, updates, limits).

## ADR-022 — Receipts in S3-compatible object storage
**Status:** Accepted (2026-10-15). Supersedes the "receipts stay on local disk" part of ADR-021.

**Context:** Phase 8 calls for a production object-storage adapter. On the single server (ADR-021) receipts sat on a Docker volume, so losing the instance meant relying on the nightly archive, and moving to several servers was blocked. The user chose S3 for production receipts.

**Decision:**
- **`S3ObjectStorage`** (`app/integrations/storage/s3.py`, boto3) implements the existing `ObjectStorage` port. `STORAGE_BACKEND=local|s3` selects the adapter through `build_storage(settings)`, used by both the API and the worker. Settings: `S3_BUCKET`, `S3_PREFIX`, `S3_REGION`, `S3_ENDPOINT_URL` (S3-compatible servers only), `S3_SERVER_SIDE_ENCRYPTION` (`AES256` by default, `aws:kms` with `S3_KMS_KEY_ID`, empty for servers without SSE), `S3_TIMEOUT_SECONDS`.
- **Write-once is enforced by S3**, with `If-None-Match: *` on every `PutObject`: an existing key is refused (`412` → `ObjectAlreadyExists`) without a check-then-write race. Keys keep the local adapter's safety check.
- **Credentials never pass through Settings**: boto3's default chain supplies them (the EC2 instance role in production, `AWS_*` variables for a local server). Errors carry only the S3 error code and HTTP status, never the bucket, key or message.
- **Readiness** (`GET /ready`) now also checks storage (`HeadBucket` for S3, a writable root for local files), so a missing bucket or lost permission shows up in health checks.
- **Production** (`docker-compose.prod.yml`) uses `STORAGE_BACKEND=s3` and requires `S3_BUCKET` and `AWS_REGION`; the receipts volume is gone. The bucket is private, encrypted and versioned; the instance role may put, get and delete objects in it and list it, nothing else (`docs/DEPLOYMENT.md` §1). The metadata hop limit must be 2 so containers can reach the role's credentials.
- **Backups** (`deploy/backup.sh`) now cover the database and the QuickBooks token only; receipts are protected by bucket versioning (optionally cross-region replication).
- **Tests:** moto's in-process S3 for the adapter (`tests/unit/test_s3_storage.py`); an opt-in live test against a real S3-compatible server (`S3_LIVE=1 pytest -m s3_live`) that also uploads through the API, runs extraction and reads the receipt back. `docker compose --profile s3 up -d` starts a local SeaweedFS server for it (MinIO no longer publishes images).

**Why:** S3 gives durability and versioning the single server can't, keeps receipts out of the instance's blast radius, and is the prerequisite for running more than one API or worker. Conditional writes keep the evidence guarantee the local adapter had.

**Consequences:**
- The local adapter stays the default for development and tests.
- Restoring an old database dump leaves newer receipts in the bucket, unreferenced; versioning, not the dump, is how a deleted receipt comes back.
- Receipts are served through the API (`GET /receipts/{id}/content`, hash-checked), not presigned URLs, so authorization stays in one place.
