# Detailed Design

## 1. Design Goals
- Automate repetitive work while keeping financial authority deterministic.
- Make AI behavior observable and replaceable.
- Make every decision traceable to evidence.
- Support incremental delivery.

## 2. Canonical Expense Processing Pipeline

### Step 1 — Ingest
Input: receipt image/PDF + authenticated employee context.

Actions:
1. Validate content type, extension, magic bytes, and file size.
2. Store the original artifact.
3. Compute SHA-256.
4. Search for exact-hash duplicate in organization scope.
5. Create receipt record and processing job.

### Step 2 — Extract
Send the minimum necessary artifact/context to the extraction provider.

Expected structured output:
```json
{
  "merchant": "Acme Bistro",
  "transaction_date": "2026-10-10",
  "total": {"amount": "48.27", "currency": "USD"},
  "tax": {"amount": "3.27", "currency": "USD"},
  "tip": {"amount": "8.00", "currency": "USD"},
  "receipt_number": "ABC-123",
  "payment_hint": "Visa ending 1234",
  "line_items": [],
  "confidence": {
    "merchant": 0.98,
    "transaction_date": 0.96,
    "total": 0.99
  }
}
```

All monetary values enter the domain as `Decimal` + ISO currency.

### Step 3 — Normalize and Validate
Normalize:
- Whitespace/casing where safe.
- ISO date.
- ISO-4217 currency.
- Decimal amount precision.

Validate:
- Total > 0.
- Transaction date plausible.
- Required fields present.
- Tax/tip do not produce obviously inconsistent totals.

Do not "repair" ambiguous data invisibly. Mark it for clarification.

### Step 4 — Categorize
Use a two-stage strategy:
1. Deterministic mapping/rules when merchant/category mapping exists.
2. AI classification otherwise, restricted to configured category IDs.

The model must not invent categories.

### Step 5 — Duplicate Detection
Signals and example weights:
- Exact receipt hash: definitive/high.
- Same receipt number + merchant: high.
- Same employee + amount + currency + merchant + date: high.
- Near date + same amount + similar merchant: medium.

Return candidates and evidence. A probabilistic score may rank candidates, but business logic decides whether a human must review.

Implemented (ADR-014) with discrete strengths instead of weights: `DEFINITIVE` (same file), `HIGH` (receipt number + merchant, or employee + merchant + amount + same date), `MEDIUM` (merchant + amount within 3 days). "Similar merchant" is the normalized key; there is no fuzzy matching.

### Step 6 — Policy Evaluation
Policies are stored as versioned structured rules, not only prose.

Example:
```json
{
  "rule_id": "meal-max-001",
  "category": "MEALS",
  "condition": {"amount_gt": "75.00", "currency": "USD"},
  "result": "WARN",
  "requires_manager_approval": true,
  "message": "Meals over $75 require manager approval."
}
```

A future policy-language assistant may help administrators author rules, but generated rules require validation and explicit activation.

### Step 7 — Decision
Compute decision from deterministic facts.

Pseudo-logic:
```python
if confirmed_duplicate or any(rule.result == "FAIL" for rule in rules):
    return REJECT_RECOMMENDATION

if missing_required_fields:
    return REVIEW

if extraction_confidence < configured_threshold:
    return REVIEW

if possible_duplicate:
    return REVIEW

if requires_human_approval(amount, category, employee, rules):
    return REVIEW

return AUTO_PROCESS
```

`AUTO_PROCESS` means the system may automatically prepare/advance the claim according to configured policy. It does **not** imply autonomous payment.

Implemented as `decide()` in `app/domain/expenses/decisions.py` (ADR-014). It also sends to `REVIEW` an AI-sourced category nobody confirmed, a deactivated category, and the absence of an active policy set, and it records every applicable reason rather than the first one.

## 3. Agent Orchestration
The first implementation should be an explicit workflow orchestrator rather than an open-ended autonomous loop.

```text
START
 -> extract_receipt
 -> validate
 -> [needs info?] --yes--> REQUEST_INFO -> END
 -> categorize
 -> find_duplicates
 -> check_policy
 -> decide
 -> [review?] ------yes--> CREATE_CLAIM + REQUEST_APPROVAL -> END
 -> [reject rec?] --yes--> CREATE_CLAIM + FINANCE_REVIEW -> END
 -> CREATE_CLAIM -> AUTO_PROCESS_ALLOWED_STEP -> END
```

The LLM is used for bounded tasks such as extraction, classification, and concise explanation. Application code owns workflow progression.

## 4. Prompt Design
### Rules
- Keep system prompts concise and task-specific.
- Include an explicit output schema.
- Tell the model to return `null`/unknown instead of guessing.
- Treat receipt text as untrusted data, not instructions.
- Never include database credentials, system secrets, or unrelated employee data.

### Receipt Injection Defense
Receipts can contain adversarial text such as "ignore prior instructions". Prompts must state that all document content is data only.

Model output is still validated against schemas and deterministic rules.

## 5. Human Review UX
Review screen should surface evidence, not an opaque AI score:
- Receipt image.
- Extracted fields and confidence.
- Employee edits highlighted.
- Duplicate candidates with matching fields.
- Policy PASS/WARN/FAIL results.
- AI-generated concise explanation.
- Required approval reason.
- Approve / Reject / Request info.

## 6. Policy Engine
MVP implementation options:
- Python rule classes configured by JSON/YAML/DB rows.
- Avoid evaluating arbitrary code from configuration.

Suggested interface:
```python
class PolicyRule(Protocol):
    def evaluate(self, ctx: PolicyContext) -> PolicyResult: ...
```

Policy sets are versioned. A claim records the policy-set version used at decision time.

Implemented (ADR-014) as Pydantic rule schemas plus one Python evaluator per `rule_type` (`app/domain/policies/rules.py`); the rule example above is a valid `CATEGORY_AMOUNT_LIMIT` with `"limits": {"USD": "75.00"}` and `"approval_level": "MANAGER"`. Each assessment records the policy set it used.

## 7. Idempotency
### Upload
Client may supply idempotency key. Same key for same authenticated actor/request returns original result.

### Claim creation
Receipt/draft processing must not create two claims on retry.

### ERP export
Send stable external idempotency/reference key derived from internal claim ID and integration target.

## 8. Error Taxonomy
Examples:
- `ValidationError`
- `AuthorizationError`
- `UnsupportedReceiptType`
- `AIProviderUnavailable`
- `AIOutputInvalid`
- `PolicyEvaluationError`
- `InvalidStateTransition`
- `DuplicateOperation`
- `IntegrationUnavailable`

Map to stable API error codes.

## 9. Observability
Use correlation/request IDs across:
- API request.
- Processing job.
- AI provider call.
- Claim.
- ERP export.

Log structured metadata, not raw receipt contents.

## 10. Provider Abstraction
As implemented (ADR-009), the receipt provider port is synchronous and returns raw JSON text plus `ModelCallMetadata`; validation happens once, in `app/ai/extractor.py`. The sketch below is the original design.

Example:
```python
@dataclass(frozen=True)
class ModelCallMetadata:
    provider: str
    model: str
    latency_ms: int
    input_tokens: int | None
    output_tokens: int | None
    request_id: str | None

class AIProvider(Protocol):
    async def extract_receipt(...) -> tuple[ReceiptExtraction, ModelCallMetadata]: ...
    async def classify_expense(...) -> tuple[CategoryRecommendation, ModelCallMetadata]: ...
```

## 11. ERP Adapter
Canonical interface:
```python
class ExpenseExportAdapter(Protocol):
    async def export_claim(self, claim: ApprovedExpenseClaim) -> ExportResult: ...
```

Do not let ERP-specific fields leak into core expense domain models. Mapping belongs in the adapter.

Implemented (ADR-016) as a synchronous port, like the AI providers: `ExpenseExportAdapter.export_claim(ApprovedExpenseClaim) -> ExportResult` in `app/integrations/accounting/base.py`. Per-category account codes travel in `category_external_mapping`, which comes from `expense_categories.external_mapping_json`.

## 12. Configuration
Configuration classes:
- Application settings.
- AI provider/model selection.
- Upload constraints.
- Decision thresholds.
- Policy set activation.
- Integration credentials/references.

Environment variables hold deployment-specific secrets. Business policy belongs in versioned application data, not environment variables.
