# Security and Privacy

## 1. Security Objectives
Protect:
- Employee identity and organizational data.
- Receipt/invoice contents.
- Payment-related hints.
- Financial claim data.
- Approval authority.
- ERP/accounting credentials.
- LLM/API credentials.

## 2. Threat Model Highlights
### Unauthorized Data Access
Risk: employee reads another employee's expenses.
Controls:
- Server-derived tenant/user identity.
- Repository/service authorization checks.
- Object-storage access through controlled endpoints or short-lived scoped URLs.
- Authorization tests for every resource type.

### Privilege Escalation
Risk: employee calls approval endpoint or manipulates approver ID.
Controls:
- Role + relationship checks server-side.
- Never trust role/organization/approver authority from client payload.
- Audit denied/suspicious attempts at appropriate rate.

Implemented (ADR-015): approval authority is the step's server-side assignment (an admin-set approver, or the `FINANCE` pool) plus the caller's role from the identity provider. Request bodies carry only a comment, question or rejection reason. Nobody acts on their own claim, one person can't fill two steps of one submission, and `ADMIN` grants configuration rights, not approval authority. Self-assignment as approver is refused at configuration time and by a check constraint. Not yet: auditing denied attempts.

### Prompt Injection Through Receipts
Risk: text in uploaded receipt tries to instruct the model.
Controls:
- Treat document content as untrusted data.
- Narrow task-specific prompts.
- Structured output schemas.
- No arbitrary tool access during extraction.
- Deterministic policy and authorization after model output.

Phase 2 status (ADR-009):
- The system prompt declares the document untrusted data with no authority; receipt content travels only as a document/image block, never interpolated into prompt text.
- Extraction has no tools. Output is constrained by a JSON schema and then strictly validated: unknown keys such as `approved` or `decision` reject the whole output.
- Deterministic checks (amount consistency, dates, confidence thresholds) run after validation, so a model that is "convinced" to report a wrong total with high confidence still lands in `NEEDS_REVIEW` when the numbers don't add up.
- Covered by unit tests (`tests/unit/test_extractor.py`, `test_extraction_schema.py`) and by adversarial cases in the opt-in evaluation set (`evals/receipts_v1.json`).

Phase 3 status (ADR-013): categorization has to send receipt-derived text (merchant, line items) as prompt text. It is JSON-encoded with `<` and `>` escaped inside fixed delimiters, so it can't close its block. The output schema restricts the category to the organization's active codes, and the categorizer rejects any other code. The model can't create, approve or reject anything; its category is applied only above the confidence threshold, only to a draft with no category, and never over a mapping or the employee's choice. Remaining risk: injected text could steer the model to a wrong but offered category that slips under a policy limit. Phase 4 (ADR-014) treats AI-sourced categories as unconfirmed: an assessment of a draft whose category came from the AI is always `REVIEW` (`CATEGORY_UNCONFIRMED`) until the employee confirms it or a merchant mapping sets it. The decision takes no model output as input, so a model can't turn a policy `FAIL` into anything else.

### Malicious File Upload
Controls:
- MIME/magic-byte checks.
- File size/page limits.
- Randomized object keys.
- Malware-scanning integration point.
- Never execute uploaded files.

Phase 1 status:
- Done: magic-byte allow-list (JPEG/PNG/PDF), with declared type and extension cross-checked. Bounded reads that stop soon after `MAX_UPLOAD_BYTES` is exceeded. Server-generated, organization-scoped UUID object keys; key validation stops path traversal in local storage. Write-once storage (`put` never overwrites).
- Not yet: malware scanning, and PDF page limits. Oversized PDFs are rejected by the provider API as a non-retryable error (`AI_PROVIDER_ERROR`), but a page cap before sending would bound cost.
- Gap: the multipart body is parsed, and spooled to disk by Starlette, before authentication and the size check run. Production must also cap request body size at the proxy/WAF, slightly above `MAX_UPLOAD_BYTES`.

### Duplicate/Replay Submission
Controls:
- Receipt hashing.
- Idempotency keys.
- Duplicate detection on more than one signal (file hash, receipt number, employee, merchant, amount, date), done by deterministic code, never by the model (ADR-014). The same file on an earlier draft recommends rejection; weaker matches go to review. Detection is advisory: nothing is discarded automatically.
- State-transition enforcement.
- Webhook replay protection.

### Secret Leakage
Controls:
- `.env` ignored.
- Secret manager in production.
- Log redaction.
- Never place credentials in prompts.
- Rotate leaked credentials immediately.

### Over-Autonomous Financial Action
Controls:
- LLM cannot directly trigger payment.
- Approval limits are deterministic/configured.
- Tool scopes are narrow.
- Consequential writes generate audit events.

## 3. Authentication
MVP may use a development authentication stub behind a clear interface.

**Implemented (ADR-007):** `app/security/authentication.py` defines the `Authenticator` protocol. `DevTokenAuthenticator` maps static bearer tokens from `DEV_AUTH_TOKENS` to a user, organization and roles. Settings validation refuses `DEV_AUTH_TOKENS` when `APP_ENV=production`, so production can't start with the stub enabled; with no authenticator configured, every request is 401 (fail closed). Tokens are excluded from settings `repr` and `model_dump`.

**Implemented (ADR-020):** users sign in with a password stored in the application, with Google, or with any OpenID Connect provider added by configuration. Accounts exist only by admin invitation.
- Passwords: Argon2id; 12–128 characters, no composition rules; the email itself refused. Five failures lock the account for 15 minutes. Every failure gets the same answer and the same hashing work, so responses don't reveal which emails have accounts. Password storage was explicitly requested, and ADR-020 records its review.
- OIDC: authorization code + PKCE (S256), `state` bound to the browser with a cookie, `nonce`. ID tokens are checked against the provider's JWKS (asymmetric algorithms only), plus issuer, audience/`azp` and expiry. Email matching is allowed only for providers marked `trust_email` (Google); others must be linked from a signed-in account first. Roles never come from the provider.
- Sessions: a random 256-bit token in an HttpOnly, SameSite=Lax cookie (Secure with the `__Host-` prefix; required in production), stored as a digest and checked on every request. At most 12 hours, 2 hours idle. Sign-out, disabling, and password resets take effect on the next request.
- CSRF: cookie-authenticated writes and every sign-in POST need `X-CSRF-Protection: 1`; there is no CORS.
- Invitation and reset links are single-use, stored as digests, and carried in the URL fragment, so they never reach server logs.
- Audit: invitations, activation, role changes, disabling, password set/changed/reset-issued, identity links, sign-in, failed sign-in (with a reason code) and sign-out. Never a password, token, code or link.
- Open items: MFA (beyond what providers enforce), per-IP rate limiting (do it at the proxy), emailed invitations and self-service reset (need an email channel).

## 4. Authorization
Initial roles:
- `EMPLOYEE`
- `APPROVER`
- `FINANCE`
- `ADMIN`
- `AUDITOR`

Authorization includes both role and resource relationship.

Implemented (ADR-007, ADR-013, ADR-014, ADR-015):
- Receipts, extractions and expense drafts: the owner, plus `FINANCE`, `ADMIN` and `AUDITOR` in the same organization, can read. Only the owning employee edits a draft; other same-organization readers get `403`, everyone else `404`.
- Expense categories: readable by the whole organization, written by `ADMIN` only. Merchant mappings: readable by `ADMIN`, `FINANCE` and `AUDITOR`, written by `ADMIN`.
- Policy sets: readable by `ADMIN`, `FINANCE` and `AUDITOR`; created, validated and activated by `ADMIN` only. Employees see the rules that affected them through their assessments.
- Claims: visible to the owner, `FINANCE`, `ADMIN`, `AUDITOR`, and anyone an approval step of the claim was ever assigned to (they keep read access to what they decided). Only the owner submits. Audit history per claim: `FINANCE`, `ADMIN`, `AUDITOR`. Approver assignments: written by `ADMIN`, read by `ADMIN`, `FINANCE`, `AUDITOR`.
- Exports: requested or retried by `FINANCE` or `ADMIN`; export jobs read by `FINANCE`, `ADMIN`, `AUDITOR` (ADR-016). The external reference shown on claims is the target's entry ID, never a credential. Connector credentials (ADR-017) come from the environment or a secret manager and are read only by the worker; they are `SecretStr` settings, excluded from reprs and dumps, and never logged. The QuickBooks refresh token rotates: the newest is kept by a `TokenStore` (`var/qbo/refresh_token` in development, gitignored; production needs a secret-manager store). Export error codes are stored without response bodies, which can echo document values. Live connector tests are opt-in and post only synthetic entries to a sandbox or the local ERPNext.
- Approvers assigned to any step of a claim can read that claim's receipt (metadata, file and extraction), draft and draft assessment, and nothing else of the employee's (ADR-018). It's read-only: editing and assessing stay with the owner, finance and admin. Before ADR-018 they saw only the claim and its assessment. Notifications carry IDs only, and the log adapter logs IDs only.
- Assessments: run by the owning employee, `FINANCE` or `ADMIN` (they write evidence, so `AUDITOR` only reads); read by whoever can read the draft. A duplicate finding shows the other draft's ID only to callers who can read that draft, so an employee learns that a matching expense exists but not whose it is.

Examples:
- Employee: own claims only.
- Approver: assigned approval requests and associated evidence.
- Finance: organization claims according to policy.
- Auditor: read-only scoped access.
- Admin: configuration, not automatically unrestricted secret access.

### Reimbursement details (ADR-019)
- A report's Zelle account or check payee and mailing address are personal financial data. The API returns them to the report's employee, `FINANCE` and `ADMIN` only; approvers and auditors see the method (`details_visible: false`).
- They are validated server-side (email or US mobile; US address); errors name the field and never echo the value. They are never written to audit events (which record the method and changed field names only), notifications or logs, and never included in the accounting export.
- Stored in plain columns, protected by database encryption at rest and access control; field-level encryption and a retention period are open items. The system records how to pay; it never pays.

### Web UI (ADR-018)
- Same origin as the API (Vite proxy in development, a reverse proxy in production); the API sets no CORS headers.
- Responsive down to phone width (ADR-019); the same pages and the same API authorization on every device.
- Sign-in uses the HttpOnly session cookie (ADR-020), which page scripts can't read; every request carries `X-CSRF-Protection: 1`. Development tokens still live in `sessionStorage`, never `localStorage`. The UI loads no third-party scripts (provider logos are CSS) and never renders HTML from data (React escaping; no `dangerouslySetInnerHTML`).
- Receipt files are fetched with the token into revocable blob URLs. The file endpoint re-checks the SHA-256 and sends `nosniff`, `no-store` and a sandboxing CSP, so an uploaded file can't be served as something else or run script.

## 5. Data Protection
- TLS 1.2+ in production, preferably current platform defaults.
- Encryption at rest via database/object-storage platform. Receipts (ADR-022): a private, versioned S3 bucket; every upload also requests SSE (`AES256`, or KMS with a configured key). The instance role can put, get and delete objects and list the bucket, nothing else; access keys are never configured or stored.
- Backups encrypted and access controlled.
- Card/payment hints masked; do not store full PAN unless a separately reviewed PCI-compliant requirement is introduced.
- Single-server deployment (ADR-021): Caddy serves TLS (Let's Encrypt) with HSTS, a Content-Security-Policy, `X-Frame-Options: DENY`, `nosniff` and `Referrer-Policy: no-referrer`. Only ports 80 and 443 are open; Postgres and the API listen on the internal compose network only. Containers run as a non-root user. Disk encryption comes from the encrypted EBS volume; backups are written owner-only and uploaded with S3 server-side encryption to a private bucket. Secrets are in a mode-600 `.env` on the server, never in images (`.dockerignore`) or git. The proxy's access log omits OAuth `code`/`state` parameters and all headers, and uvicorn's access log is off.

## 6. LLM Data Handling
Implemented (ADR-009, ADR-010):
- Sent to Anthropic per extraction: the receipt file (base64 PDF or image) and the fixed extraction prompt. No employee, organization, user or policy data, and no credentials.
- Sent per categorization (ADR-013): the merchant name, line-item descriptions and the organization's active category codes, names and descriptions. No amount, employee, organization or user data.
- With `AI_PROVIDER=ollama` (ADR-011) nothing leaves the worker's host: the same prompt and image go to a local Ollama server. Keep `OLLAMA_BASE_URL` on localhost or a private network; Ollama has no authentication of its own.
- The Ollama path renders PDFs with PDFium (`pypdfium2`) inside the worker, so the worker parses untrusted PDFs. Rendering is size-bounded (at most 1120 × 2240 px) and limited to single-page documents; keep `pypdfium2` patched, and run the worker with minimal filesystem and network access.
- Stored: the validated, redacted output and call metadata (provider, model, prompt version, latency, tokens, provider request ID). No prompts, raw responses or reasoning. A categorization stores the chosen category, confidence and a rationale of at most 300 characters with card numbers masked.
- Employee-entered free text on drafts (merchant, business purpose, project, client) has card-number-length digit runs masked before storage. Audit events record which draft fields changed, never their values; the values live in the draft and its revision snapshots.
- Card numbers are masked during validation, before anything is stored, returned or logged.
- Only the worker process reads `ANTHROPIC_API_KEY`; the API process never builds a provider. The key is a `SecretStr`, excluded from settings `repr` and dumps.
- Logs carry job IDs, attempts and error codes only. Validation errors report failing field paths, never values.

Before production:
- Document which fields/artifacts are sent to each provider.
- Configure provider data-retention/privacy settings appropriate to customer requirements.
- Minimize unrelated employee/company context.
- Avoid sending secrets and authentication tokens.
- Store sanitized structured outputs and metadata needed for audit, not hidden reasoning.

## 7. Logging
Allowed:
- IDs.
- Status codes.
- Timing.
- Error codes.
- Sanitized rule/model metadata.

Avoid:
- Raw receipt text/images.
- Full business-purpose comments when unnecessary.
- Full provider prompts/responses in standard application logs.
- Tokens/passwords/API keys.

## 8. Audit Integrity
- Audit events are application-append-only.
- Normal users cannot update/delete audit events.
- Consider cryptographic chaining/WORM storage only if compliance requirements demand it.

## 9. Dependency/Supply Chain
- Pin/lock dependencies.
- Use automated dependency vulnerability scanning in CI.
- Container image scanning before production.
- Review licenses for included open-source components and copied code.

## 10. Security Gates Before Production
- Authentication integrated.
- Authorization test suite passes.
- Threat model reviewed.
- File scanning implemented or accepted with documented risk.
- Secret management configured.
- Backup/restore tested. The scripts (`deploy/backup.sh`, `deploy/restore.sh`) were run against a local copy of the production stack; repeat on the real server before the pilot (`docs/DEPLOYMENT.md` §8).
- LLM provider privacy/configuration reviewed.
- No real financial payment capability without a separate security review.
