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
