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
