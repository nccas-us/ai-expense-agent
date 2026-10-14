"""Expense draft use cases (Phase 3, ADR-013).

`DraftEngine` holds the rules shared by the extraction worker (which creates drafts), the
categorization worker (which may prefill a category) and the API (employee corrections). It
works inside the caller's transaction and never commits. `ExpenseDraftService` is the API
use case and owns its transaction.

Categorization order: a merchant mapping (deterministic) wins; otherwise, if the organization
has active categories, an EXPENSE_CATEGORIZATION job asks the AI. An employee's own category
choice is never replaced.
"""

import enum
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final, Literal

from sqlalchemy.orm import Session

from app.domain.audit.events import ActorType, AuditAction, EntityType
from app.domain.errors import AuthorizationError, DraftLocked, InvalidCategory, NotFound
from app.domain.expenses.categories import (
    DEFAULT_CATEGORIZATION,
    CategorizationConfig,
    CategorySource,
    RecommendationSource,
    normalize_merchant,
)
from app.domain.expenses.claims import ClaimStatus, draft_editable
from app.domain.expenses.drafts import (
    DEFAULT_DRAFT_VALIDATION,
    MATERIAL_FIELDS,
    SOURCED_FIELDS,
    DraftContent,
    DraftField,
    DraftStatus,
    DraftValidationConfig,
    FieldSource,
    assess_draft,
)
from app.domain.money import Money
from app.domain.processing.jobs import JobStatus, JobType
from app.domain.receipts.extraction import ExtractionField, ExtractionIssue, ExtractionIssueCode
from app.persistence.db import utcnow
from app.persistence.models import (
    AuditEvent,
    CategoryRecommendation,
    ExpenseDraft,
    ExpenseDraftRevision,
    MerchantCategoryMapping,
    ProcessingJob,
    ReceiptExtraction,
)
from app.persistence.repositories.audit_events import AuditEventRepository
from app.persistence.repositories.expense_categories import ExpenseCategoryRepository
from app.persistence.repositories.expense_claims import ExpenseClaimRepository
from app.persistence.repositories.expense_drafts import ExpenseDraftRepository
from app.persistence.repositories.processing_jobs import ProcessingJobRepository
from app.persistence.repositories.receipt_extractions import ReceiptExtractionRepository
from app.security.authorization import (
    can_edit_expense_draft,
    can_view_expense_draft,
    can_view_receipt_org_wide,
)
from app.security.principal import Principal


class _Unset(enum.Enum):
    UNSET = enum.auto()


UNSET: Final = _Unset.UNSET
Unset = Literal[_Unset.UNSET]


@dataclass(frozen=True)
class DraftUpdate:
    """An employee correction. UNSET leaves a field alone; None clears it. Setting a sourced
    field to its current value confirms it: the source becomes EMPLOYEE and the extraction's
    warnings for it are cleared."""

    merchant: str | Unset | None = UNSET
    transaction_date: date | Unset | None = UNSET
    amount: Money | Unset | None = UNSET
    category_id: uuid.UUID | Unset | None = UNSET
    business_purpose: str | Unset | None = UNSET
    project_code: str | Unset | None = UNSET
    client_name: str | Unset | None = UNSET


@dataclass(frozen=True)
class RecommendationView:
    recommendation_id: uuid.UUID
    source: RecommendationSource
    category_id: uuid.UUID | None
    confidence: float | None
    rationale: str | None
    applied: bool
    draft_version: int
    provider: str | None
    model: str | None
    prompt_version: str | None
    created_at: datetime


@dataclass(frozen=True)
class DraftView:
    draft_id: uuid.UUID
    receipt_id: uuid.UUID
    extraction_id: uuid.UUID
    employee_user_id: uuid.UUID
    status: DraftStatus
    version: int
    merchant: str | None
    transaction_date: date | None
    amount: dict[str, str] | None
    category_id: uuid.UUID | None
    category_source: CategorySource | None
    business_purpose: str | None
    project_code: str | None
    client_name: str | None
    field_sources: dict[str, str]
    issues: list[dict[str, Any]]
    validation_config_version: str
    category_recommendation: RecommendationView | None
    # Status of the AI categorization job, if one was ever needed.
    categorization_status: JobStatus | None
    # The claim made by submitting this draft, if any (Phase 5).
    claim_id: uuid.UUID | None
    claim_status: ClaimStatus | None
    created_at: datetime
    updated_at: datetime


def draft_content(draft: ExpenseDraft) -> DraftContent:
    amount = (
        Money(draft.amount, draft.currency)
        if draft.amount is not None and draft.currency is not None
        else None
    )
    return DraftContent(
        merchant=draft.merchant,
        transaction_date=draft.transaction_date,
        amount=amount,
        category_id=draft.category_id,
        business_purpose=draft.business_purpose,
        project_code=draft.project_code,
        client_name=draft.client_name,
    )


def draft_sources(draft: ExpenseDraft) -> dict[DraftField, FieldSource]:
    return {
        DraftField(name): FieldSource(value) for name, value in draft.field_sources_json.items()
    }


def extraction_issues(extraction: ReceiptExtraction) -> list[ExtractionIssue]:
    return [
        ExtractionIssue(
            code=ExtractionIssueCode(issue["code"]),
            field=ExtractionField(issue["field"]) if issue.get("field") else None,
            details=issue.get("details") or {},
        )
        for issue in extraction.issues_json
    ]


def _snapshot(draft: ExpenseDraft) -> dict[str, Any]:
    """Every field, JSON-safe, as stored in an immutable revision."""
    return {
        "status": draft.status,
        "merchant": draft.merchant,
        "transaction_date": draft.transaction_date.isoformat() if draft.transaction_date else None,
        "amount": _money_json(draft.amount, draft.currency),
        "category_id": str(draft.category_id) if draft.category_id else None,
        "category_source": draft.category_source,
        "business_purpose": draft.business_purpose,
        "project_code": draft.project_code,
        "client_name": draft.client_name,
        "field_sources": dict(draft.field_sources_json),
        "issue_codes": sorted({issue["code"] for issue in draft.issues_json}),
    }


def _money_json(amount: Decimal | None, currency: str | None) -> dict[str, str] | None:
    if amount is None or currency is None:
        return None
    return {"amount": str(amount), "currency": currency}


class DraftEngine:
    """Draft rules shared by the workers and the API. Never commits."""

    def __init__(
        self,
        session: Session,
        validation: DraftValidationConfig = DEFAULT_DRAFT_VALIDATION,
        categorization: CategorizationConfig = DEFAULT_CATEGORIZATION,
    ) -> None:
        self._session = session
        self._validation = validation
        self._categorization = categorization
        self._drafts = ExpenseDraftRepository(session)
        self._categories = ExpenseCategoryRepository(session)
        self._extractions = ReceiptExtractionRepository(session)
        self._jobs = ProcessingJobRepository(session)
        self._audit = AuditEventRepository(session)

    @property
    def categorization(self) -> CategorizationConfig:
        return self._categorization

    def create_from_extraction(
        self, extraction: ReceiptExtraction, employee_user_id: uuid.UUID, now: datetime
    ) -> ExpenseDraft | None:
        """Prefill a draft from a new extraction. Returns None if the receipt already has one:
        a re-extraction must not overwrite the employee's corrections."""
        org = extraction.organization_id
        if self._drafts.get_for_receipt(org, extraction.receipt_id) is not None:
            return None
        draft = ExpenseDraft(
            id=uuid.uuid4(),
            organization_id=org,
            employee_user_id=employee_user_id,
            receipt_id=extraction.receipt_id,
            extraction_id=extraction.id,
            version=1,
            merchant=extraction.merchant,
            transaction_date=extraction.transaction_date,
            amount=extraction.total_amount,
            currency=extraction.currency,
            category_id=None,
            category_source=None,
            business_purpose=None,
            project_code=None,
            client_name=None,
            field_sources_json={
                field.value: FieldSource.EXTRACTION.value for field in SOURCED_FIELDS
            },
        )
        mapping = self._apply_merchant_mapping(draft)
        self._reassess(draft, extraction, now.date())
        self._drafts.add(draft)
        self._session.flush()  # the draft must exist before rows that reference it
        self._record_revision(draft, ActorType.SYSTEM, None, sorted(SOURCED_FIELDS))
        self._audit_event(
            draft,
            AuditAction.EXPENSE_DRAFT_CREATED,
            ActorType.SYSTEM,
            None,
            None,
            {
                "receipt_id": str(draft.receipt_id),
                "extraction_id": str(extraction.id),
                "version": draft.version,
                "status": draft.status,
                "issue_codes": sorted({issue["code"] for issue in draft.issues_json}),
            },
        )
        if mapping is not None:
            self._record_mapping_recommendation(draft, mapping, ActorType.SYSTEM, None, None)
        else:
            self._request_ai_categorization(draft, extraction, now)
        return draft

    def recategorize_after_merchant_change(
        self,
        draft: ExpenseDraft,
        now: datetime,
        actor_type: ActorType,
        actor_id: uuid.UUID | None,
        request_id: str | None,
    ) -> bool:
        """Re-run categorization for the draft's new merchant unless the employee chose the
        category. Call after the version bump. Returns whether the category changed."""
        if draft.category_source == CategorySource.EMPLOYEE:
            return False
        changed = draft.category_id is not None
        draft.category_id = None
        draft.category_source = None
        mapping = self._apply_merchant_mapping(draft)
        if mapping is not None:
            self._record_mapping_recommendation(draft, mapping, actor_type, actor_id, request_id)
            return True
        self._request_ai_categorization(draft, self._extraction_for(draft), now)
        return changed

    def reassess(self, draft: ExpenseDraft, today: date) -> None:
        self._reassess(draft, self._extraction_for(draft), today)

    def record_revision(
        self,
        draft: ExpenseDraft,
        actor_type: ActorType,
        actor_id: uuid.UUID | None,
        changed_fields: list[DraftField],
    ) -> None:
        self._record_revision(draft, actor_type, actor_id, changed_fields)

    def audit_event(
        self,
        draft: ExpenseDraft,
        action: AuditAction,
        actor_type: ActorType,
        actor_id: uuid.UUID | None,
        request_id: str | None,
        metadata: dict[str, Any],
    ) -> None:
        self._audit_event(draft, action, actor_type, actor_id, request_id, metadata)

    def _extraction_for(self, draft: ExpenseDraft) -> ReceiptExtraction:
        extraction = self._extractions.get(draft.organization_id, draft.extraction_id)
        if extraction is None:
            raise RuntimeError(f"Draft {draft.id} references a missing extraction.")
        return extraction

    def _reassess(self, draft: ExpenseDraft, extraction: ReceiptExtraction, today: date) -> None:
        assessment = assess_draft(
            draft_content(draft),
            draft_sources(draft),
            extraction_issues(extraction),
            self._validation,
            today,
        )
        draft.status = assessment.status.value
        draft.issues_json = [
            {
                "code": issue.code.value,
                "field": issue.field.value if issue.field else None,
                "details": dict(issue.details),
            }
            for issue in assessment.issues
        ]
        draft.validation_config_version = self._validation.version

    def _apply_merchant_mapping(self, draft: ExpenseDraft) -> MerchantCategoryMapping | None:
        if draft.merchant is None:
            return None
        key = normalize_merchant(draft.merchant)
        if not key:
            return None
        mapping = self._categories.find_mapping(draft.organization_id, key)
        if mapping is None:
            return None
        category = self._categories.get(draft.organization_id, mapping.category_id)
        # A mapping to a deactivated category no longer applies; fall through to the AI.
        if category is None or not category.active:
            return None
        draft.category_id = category.id
        draft.category_source = CategorySource.MERCHANT_MAPPING.value
        return mapping

    def _record_mapping_recommendation(
        self,
        draft: ExpenseDraft,
        mapping: MerchantCategoryMapping,
        actor_type: ActorType,
        actor_id: uuid.UUID | None,
        request_id: str | None,
    ) -> None:
        recommendation = CategoryRecommendation(
            id=uuid.uuid4(),
            organization_id=draft.organization_id,
            draft_id=draft.id,
            draft_version=draft.version,
            source=RecommendationSource.MERCHANT_MAPPING.value,
            category_id=mapping.category_id,
            confidence=None,
            applied=True,
            merchant_mapping_id=mapping.id,
            rationale=None,
            config_version=self._categorization.version,
        )
        self._drafts.add_recommendation(recommendation)
        self._audit_event(
            draft,
            AuditAction.EXPENSE_CATEGORY_RECOMMENDED,
            actor_type,
            actor_id,
            request_id,
            {
                "recommendation_id": str(recommendation.id),
                "source": recommendation.source,
                "category_id": str(mapping.category_id),
                "merchant_mapping_id": str(mapping.id),
                "applied": True,
                "draft_version": draft.version,
                "config_version": self._categorization.version,
            },
        )

    def _request_ai_categorization(
        self, draft: ExpenseDraft, extraction: ReceiptExtraction, now: datetime
    ) -> None:
        has_input = draft.merchant is not None or any(
            item.get("description") for item in extraction.line_items_json
        )
        if not has_input or not self._categories.has_active(draft.organization_id):
            return
        job = self._jobs.get_for_entity(
            draft.organization_id, JobType.EXPENSE_CATEGORIZATION, draft.id, for_update=True
        )
        if job is None:
            self._jobs.add(
                ProcessingJob(
                    id=uuid.uuid4(),
                    organization_id=draft.organization_id,
                    job_type=JobType.EXPENSE_CATEGORIZATION.value,
                    entity_id=draft.id,
                    entity_version=draft.version,
                    status=JobStatus.PENDING.value,
                    attempt_count=0,
                    available_at=now,
                )
            )
            return
        # Re-arm for the new version. Resetting attempt_count gives the new input a full retry
        # budget; it is safe because entity_version changes too, so a worker still running the
        # old version fails the (attempt_count, entity_version) fence and its result is dropped.
        job.status = JobStatus.PENDING.value
        job.entity_version = draft.version
        job.attempt_count = 0
        job.available_at = now
        job.locked_at = None
        job.last_error_code = None

    def _record_revision(
        self,
        draft: ExpenseDraft,
        actor_type: ActorType,
        actor_id: uuid.UUID | None,
        changed_fields: list[DraftField],
    ) -> None:
        self._drafts.add_revision(
            ExpenseDraftRevision(
                id=uuid.uuid4(),
                organization_id=draft.organization_id,
                draft_id=draft.id,
                version=draft.version,
                actor_type=actor_type.value,
                actor_id=actor_id,
                changed_fields_json=[field.value for field in changed_fields],
                snapshot_json=_snapshot(draft),
            )
        )

    def _audit_event(
        self,
        draft: ExpenseDraft,
        action: AuditAction,
        actor_type: ActorType,
        actor_id: uuid.UUID | None,
        request_id: str | None,
        metadata: dict[str, Any],
    ) -> None:
        # Metadata holds IDs, versions, field names and codes; never draft values.
        self._audit.append(
            AuditEvent(
                id=uuid.uuid4(),
                organization_id=draft.organization_id,
                actor_type=actor_type.value,
                actor_id=actor_id,
                action=action.value,
                entity_type=EntityType.EXPENSE_DRAFT.value,
                entity_id=draft.id,
                request_id=request_id,
                event_metadata=metadata,
            )
        )


def visible_to(principal: Principal, draft: ExpenseDraft, claims: ExpenseClaimRepository) -> bool:
    """Draft read access, including approvers assigned to the draft's claim (ADR-018)."""
    if can_view_expense_draft(principal, draft.employee_user_id):
        return True
    return can_view_expense_draft(
        principal,
        draft.employee_user_id,
        assigned_approver=claims.approver_assigned_to_receipt(
            draft.organization_id, draft.receipt_id, principal.user_id
        ),
    )


class ExpenseDraftService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._drafts = ExpenseDraftRepository(session)
        self._categories = ExpenseCategoryRepository(session)
        self._jobs = ProcessingJobRepository(session)
        self._claims = ExpenseClaimRepository(session)
        self._engine = DraftEngine(session)

    def get(self, principal: Principal, draft_id: uuid.UUID) -> DraftView:
        return self._view(self._visible_draft(principal, draft_id))

    def update(
        self,
        principal: Principal,
        draft_id: uuid.UUID,
        update: DraftUpdate,
        *,
        request_id: str | None,
        now: datetime | None = None,
    ) -> DraftView:
        now = now or utcnow()
        # Row lock: concurrent corrections (or a categorization result) apply one at a time.
        draft = self._visible_draft(principal, draft_id, for_update=True)
        if not can_edit_expense_draft(principal, draft.employee_user_id):
            raise AuthorizationError("Only the employee who owns the draft can edit it.")
        claim = self._claims.claim_for_draft(draft.organization_id, draft.id)
        if claim is not None and not draft_editable(ClaimStatus(claim.status)):
            # The report's copy is what approvers are deciding on; edits wait for a question.
            raise DraftLocked(
                "The expense's report was submitted; it can't be changed now.",
                details={"claim_id": str(claim.id), "claim_status": claim.status},
            )

        changed: set[DraftField] = set()
        merchant_value_changed = False
        sources = dict(draft.field_sources_json)

        def confirm(field: DraftField) -> None:
            if sources.get(field.value) != FieldSource.EMPLOYEE.value:
                sources[field.value] = FieldSource.EMPLOYEE.value
                changed.add(field)

        if update.merchant is not UNSET:
            if update.merchant != draft.merchant:
                draft.merchant = update.merchant
                changed.add(DraftField.MERCHANT)
                merchant_value_changed = True
            confirm(DraftField.MERCHANT)
        if update.transaction_date is not UNSET:
            if update.transaction_date != draft.transaction_date:
                draft.transaction_date = update.transaction_date
                changed.add(DraftField.TRANSACTION_DATE)
            confirm(DraftField.TRANSACTION_DATE)
        if update.amount is not UNSET:
            new_amount = update.amount.amount if update.amount else None
            new_currency = update.amount.currency if update.amount else None
            # Compare scale too: "12.5" -> "12.50" is a correction the employee made.
            if (str(new_amount), new_currency) != (str(draft.amount), draft.currency):
                draft.amount, draft.currency = new_amount, new_currency
                changed.add(DraftField.AMOUNT)
            confirm(DraftField.AMOUNT)
        if update.category_id is not UNSET:
            self._apply_employee_category(draft, update.category_id, changed)
        for field, value in (
            (DraftField.BUSINESS_PURPOSE, update.business_purpose),
            (DraftField.PROJECT_CODE, update.project_code),
            (DraftField.CLIENT_NAME, update.client_name),
        ):
            if value is not UNSET and value != getattr(draft, field.value):
                setattr(draft, field.value, value)
                changed.add(field)

        if not changed:
            # Nothing to record: an identical retry of the same correction is a no-op.
            return self._view(draft)

        draft.field_sources_json = sources
        draft.version += 1
        recategorized = (
            merchant_value_changed
            and update.category_id is UNSET
            and self._engine.recategorize_after_merchant_change(
                draft, now, ActorType.USER, principal.user_id, request_id
            )
        )
        if recategorized:
            changed.add(DraftField.CATEGORY)
        self._engine.reassess(draft, now.date())
        ordered = sorted(changed)
        self._engine.record_revision(draft, ActorType.USER, principal.user_id, ordered)
        self._engine.audit_event(
            draft,
            AuditAction.EXPENSE_DRAFT_UPDATED,
            ActorType.USER,
            principal.user_id,
            request_id,
            {
                "version": draft.version,
                "changed_fields": [field.value for field in ordered],
                "material_change": bool(changed & MATERIAL_FIELDS),
                "status": draft.status,
                "issue_codes": sorted({issue["code"] for issue in draft.issues_json}),
            },
        )
        self._session.commit()
        return self._view(draft)

    def _apply_employee_category(
        self, draft: ExpenseDraft, category_id: uuid.UUID | None, changed: set[DraftField]
    ) -> None:
        if category_id is None:
            if draft.category_id is not None:
                draft.category_id = None
                draft.category_source = None
                changed.add(DraftField.CATEGORY)
            return
        category = self._categories.get(draft.organization_id, category_id)
        if category is None or not category.active:
            # Same answer for "another organization's" and "inactive": nothing to probe.
            raise InvalidCategory("Category does not exist or is inactive.")
        if (
            draft.category_id != category.id
            or draft.category_source != CategorySource.EMPLOYEE.value
        ):
            draft.category_id = category.id
            draft.category_source = CategorySource.EMPLOYEE.value
            changed.add(DraftField.CATEGORY)

    def list_drafts(
        self,
        principal: Principal,
        *,
        employee_user_id: uuid.UUID | None,
        limit: int,
        offset: int,
    ) -> list[DraftView]:
        """Newest first. Org-wide readers see everyone's (optionally one employee's); others
        see their own."""
        if not can_view_receipt_org_wide(principal):
            if employee_user_id not in (None, principal.user_id):
                raise AuthorizationError("You can only list your own drafts.")
            employee_user_id = principal.user_id
        rows = self._drafts.list(
            principal.organization_id,
            employee_user_id=employee_user_id,
            limit=min(limit, 100),
            offset=offset,
        )
        return [self._view(row) for row in rows]

    def _visible_draft(
        self, principal: Principal, draft_id: uuid.UUID, *, for_update: bool = False
    ) -> ExpenseDraft:
        draft = self._drafts.get(principal.organization_id, draft_id, for_update=for_update)
        if draft is None or not visible_to(principal, draft, self._claims):
            raise NotFound("Expense draft not found.")
        return draft

    def _view(self, draft: ExpenseDraft) -> DraftView:
        recommendation = self._drafts.get_latest_recommendation(draft.organization_id, draft.id)
        job = self._jobs.get_for_entity(
            draft.organization_id, JobType.EXPENSE_CATEGORIZATION, draft.id
        )
        claim = self._claims.claim_for_draft(draft.organization_id, draft.id)
        return DraftView(
            draft_id=draft.id,
            receipt_id=draft.receipt_id,
            extraction_id=draft.extraction_id,
            employee_user_id=draft.employee_user_id,
            status=DraftStatus(draft.status),
            version=draft.version,
            merchant=draft.merchant,
            transaction_date=draft.transaction_date,
            amount=_money_json(draft.amount, draft.currency),
            category_id=draft.category_id,
            category_source=CategorySource(draft.category_source)
            if draft.category_source
            else None,
            business_purpose=draft.business_purpose,
            project_code=draft.project_code,
            client_name=draft.client_name,
            field_sources=dict(draft.field_sources_json),
            issues=list(draft.issues_json),
            validation_config_version=draft.validation_config_version,
            category_recommendation=_recommendation_view(recommendation)
            if recommendation
            else None,
            categorization_status=JobStatus(job.status) if job else None,
            claim_id=claim.id if claim else None,
            claim_status=ClaimStatus(claim.status) if claim else None,
            created_at=draft.created_at,
            updated_at=draft.updated_at,
        )


def _recommendation_view(row: CategoryRecommendation) -> RecommendationView:
    return RecommendationView(
        recommendation_id=row.id,
        source=RecommendationSource(row.source),
        category_id=row.category_id,
        confidence=row.confidence,
        rationale=row.rationale,
        applied=row.applied,
        draft_version=row.draft_version,
        provider=row.provider,
        model=row.model,
        prompt_version=row.prompt_version,
        created_at=row.created_at,
    )
