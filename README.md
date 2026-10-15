# AI Expense Agent

An AI-assisted expense processing platform for employee receipts, policy compliance, duplicate detection, approvals, and accounting/ERP integration.

## Vision
Reduce the manual work of expense reporting without giving an LLM uncontrolled authority over financial actions.

The system turns a receipt into a structured, auditable workflow:

```text
Employee uploads receipt
        |
        v
Receipt stored + hashed
        |
        v
AI/OCR extraction
        |
        v
Schema + business validation
        |
        +--> missing/uncertain data --> employee clarification
        |
        v
Category + duplicate detection + policy evaluation
        |
        v
Risk/confidence decision
      /   |   \
     /    |    \
AUTO   REVIEW   REJECT recommendation
  |       |          |
  |       v          v
  |    Manager/   Finance/Human
  |    Finance     review
  |       |
  +-------+
      |
      v
Expense claim
      |
      v
ERP/accounting adapter
      |
      v
Audit trail + status
```

## MVP Capabilities
- Receipt image/PDF upload.
- AI extraction of merchant, date, amount, tax/tip, currency, and line items when available.
- Structured validation and confidence handling.
- Expense categorization.
- Duplicate detection.
- Configurable expense policy checks.
- Auto-process/review/reject-recommendation decisioning.
- Human approval workflow.
- Expense claim lifecycle and immutable audit events.
- Pluggable ERP/accounting integration layer.

## Proposed Stack
- Python 3.12+
- FastAPI
- PostgreSQL
- SQLAlchemy + Alembic
- Pydantic
- Anthropic Claude via a provider abstraction
- Docker Compose
- React/TypeScript UI after API workflow is stable

## Documentation
- `CLAUDE.md` — instructions for Claude Code and project engineering rules.
- `docs/REQUIREMENTS.md` — functional and non-functional requirements.
- `docs/ARCHITECTURE.md` — system components, boundaries, and deployment view.
- `docs/DESIGN.md` — workflows, orchestration, policy engine, and AI behavior.
- `docs/DATA_MODEL.md` — entities and relationships.
- `docs/API_SPEC.md` — initial REST API contract.
- `docs/SECURITY.md` — security/privacy/authorization requirements.
- `docs/TESTING_EVALUATION.md` — software tests and AI evaluation strategy.
- `docs/ROADMAP.md` — phased implementation plan.
- `docs/DEPLOYMENT.md` — production deployment on a single AWS server (Docker Compose, TLS, backups).
- `docs/DECISIONS.md` — architecture decision log.

## Quickstart
Requires Python 3.12+ and Docker. Phases 0–5 (skeleton, receipt intake, AI extraction, expense drafts and categorization, duplicate and policy engine, claims and human approval) Phase 6 (export of approved claims: mock, QuickBooks Online and ERPNext adapters) and Phase 7 (web UI, development sign-in) are implemented; see `docs/ROADMAP.md` for what comes next.

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"
cp .env.example .env
docker compose up -d --wait        # Postgres on localhost:55432
alembic upgrade head
uvicorn --factory app.main:create_app --reload
curl localhost:8000/api/v1/ready   # {"status":"ready","checks":{"database":"ok","storage":"ok"}}

# upload a receipt as the sample dev employee from .env.example
curl -H "Authorization: Bearer dev-employee-token" -H "Idempotency-Key: demo-1" \
     -F "file=@path/to/receipt.pdf" localhost:8000/api/v1/receipts

# optional: configure a category as the sample dev admin (enables categorization)
curl -H "Authorization: Bearer dev-admin-token" -H "Content-Type: application/json" \
     -d '{"code": "MEALS", "name": "Meals", "description": "Restaurants and cafes"}' \
     localhost:8000/api/v1/expense-categories

# run extraction (separate process). AI_PROVIDER=mock (default) works offline;
# set AI_PROVIDER=anthropic and ANTHROPIC_API_KEY in .env for real extraction.
python -m app.worker --once
curl -H "Authorization: Bearer dev-employee-token" localhost:8000/api/v1/receipts/<receipt_id>/extraction

# the receipt now links to its expense draft (expense_draft_id); complete it
curl -H "Authorization: Bearer dev-employee-token" localhost:8000/api/v1/receipts/<receipt_id>
curl -X PATCH -H "Authorization: Bearer dev-employee-token" -H "Content-Type: application/json" \
     -d '{"business_purpose": "Client lunch"}' localhost:8000/api/v1/expense-drafts/<draft_id>

# optional: create and activate a policy (admin), then assess the draft
curl -H "Authorization: Bearer dev-admin-token" -H "Content-Type: application/json"      -d '{"name": "Default", "rules": [{"rule_type": "CATEGORY_AMOUNT_LIMIT", "rule_code": "meal-max",
          "category_codes": ["MEALS"], "limits": {"USD": "75.00"}, "outcome": "WARN"}]}'      localhost:8000/api/v1/policy-sets
curl -X POST -H "Authorization: Bearer dev-admin-token" localhost:8000/api/v1/policy-sets/<policy_set_id>/activate
curl -X POST -H "Authorization: Bearer dev-employee-token" localhost:8000/api/v1/expense-drafts/<draft_id>/assessments

# submit for approval: the admin assigns the sample approver, the employee submits, the approver approves
curl -X PUT -H "Authorization: Bearer dev-admin-token" -H "Content-Type: application/json" \
     -d '{"approver_user_id": "44444444-4444-4444-8444-444444444444"}' \
     localhost:8000/api/v1/approver-assignments/11111111-1111-4111-8111-111111111111
curl -X POST -H "Authorization: Bearer dev-employee-token" -H "Content-Type: application/json" \
     -d '{"title": "October trip", "reimbursement": {"method": "ZELLE", "zelle_account": "me@example.com"}}' \
     localhost:8000/api/v1/claims                                   # -> claim_id
curl -X POST -H "Authorization: Bearer dev-employee-token" -H "Content-Type: application/json" \
     -d '{"draft_id": "<draft_id>"}' localhost:8000/api/v1/claims/<claim_id>/items
curl -X POST -H "Authorization: Bearer dev-employee-token" localhost:8000/api/v1/claims/<claim_id>/submit
curl -H "Authorization: Bearer dev-approver-token" localhost:8000/api/v1/approvals/inbox
curl -X POST -H "Authorization: Bearer dev-approver-token" -H "Content-Type: application/json" \
     -d '{"comment": "Fine"}' localhost:8000/api/v1/approval-requests/<approval_request_id>/approve

# approval queued the export (EXPORT_ADAPTER=mock); the worker sends it, then the claim is EXPORTED
python -m app.worker --once
curl -H "Authorization: Bearer dev-finance-token" localhost:8000/api/v1/claims/<claim_id>
pytest
```

Web UI (`web/`, needs Node 22.12+): `cd web && npm ci && npm run dev`, then open http://localhost:5173. Run the API and the worker as above; `AI_PROVIDER=mock` keeps uploads free. In development, "Development sign-in" offers the sample identities; real accounts come from invitations.

### Accounts and sign-in (ADR-020)
Accounts exist only by invitation. Create an organization's first admin, then invite everyone else from **Users** in the UI:

```bash
python -m app.cli bootstrap-admin --org-name "Acme Inc" --email admin@acme.com --name "Ada Admin"
# prints a one-time invitation link: open it to set a password (or use Google, below)
```

Use `--org-id 00000000-0000-4000-8000-000000000001` to join the sample development organization, so the new admin sees the data created with the development tokens.

### Sign in with Google
1. In [Google Cloud Console](https://console.cloud.google.com/), create or pick a project, then open **APIs & Services → OAuth consent screen** (Google Auth Platform). Choose **External** (or **Internal** for a Google Workspace organization), enter an app name and support email, and keep the scopes `openid`, `email`, `profile`. While the app is in **Testing**, add each Gmail address that will sign in under **Test users**.
2. **APIs & Services → Credentials → Create credentials → OAuth client ID**, type **Web application**. Under **Authorized redirect URIs** add `http://localhost:5173/api/v1/auth/oidc/google/callback` (it must be `PUBLIC_BASE_URL` plus that path; add the `127.0.0.1` variant too if you browse that way, and your production https URL later).
3. Put the client ID and secret in `.env` as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, check `PUBLIC_BASE_URL`, and restart the API.
4. Invite the person's Gmail address under **Users**. They choose **Continue with Google** on the sign-in page (or on their invitation page). Google's verified email activates the invitation.

Other OpenID Connect providers (Microsoft Entra ID, Okta, Auth0, Keycloak, ...) go in `OIDC_PROVIDERS` (see `.env.example`). Unless marked `trust_email`, users link them from **My account** before using them to sign in.

API docs are served at `http://localhost:8000/docs`. `CLAUDE.md` has the full command reference.

### Deploying
`docs/DEPLOYMENT.md` deploys everything to one server (an AWS EC2 instance): `cp deploy/production.env.example .env`, fill it in, then `docker compose -f docker-compose.prod.yml up -d --build --wait`. Caddy gets the HTTPS certificate, migrations run automatically, and `deploy/backup.sh` / `deploy/restore.sh` handle backups.

## Product Positioning
This is not intended to replace a full ERP. It is an **AI-native expense workflow layer** that can integrate with ERP/accounting platforms such as ERPNext/Frappe, QuickBooks, or other enterprise systems through adapters.
