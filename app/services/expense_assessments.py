"""Expense assessment: policy evaluation, duplicate detection and the decision for the current
version of a draft (Phase 4, ADR-014).

Each assessment is a new immutable record. It names the draft version, the policy set and the
configuration versions it used, so it can be reconstructed later (NFR-005). Assessing is
deterministic and makes no model call. Submission (Phase 5) will run the same assessment.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.domain.audit.events import ActorType, AuditAction, EntityType
from app.domain.errors import AssessmentNotAvailable, AuthorizationError, NotFound
from app.domain.expenses.categories import CategorySource
from app.domain.expenses.decisions import (
    DEFAULT_DECISION,
    Decision,
    DecisionConfig,
    DecisionInput,
    DecisionReason,
    decide,
)
from app.domain.expenses.drafts import DraftStatus
from app.domain.expenses.duplicates import (
    DEFAULT_DUPLICATE_DETECTION,
    DuplicateDetectionConfig,
    DuplicateEvidence,
    DuplicateMatch,
    DuplicateSignal,
    DuplicateStrength,
    find_duplicates,
)
from app.domain.money import Money
from app.domain.policies.rules import (
    ApprovalLevel,
    PolicyContext,
    RuleResult,
    evaluate_policy,
    parse_rule,
)
from app.persistence.db import utcnow
from app.persistence.models import (
    AuditEvent,
    DuplicateFinding,
    ExpenseAssessment,
    ExpenseDraft,
    PolicyRuleResult,
    PolicySet,
)
from app.persistence.repositories.audit_events import AuditEventRepository
from app.persistence.repositories.expense_assessments import (
    DraftDuplicateRow,
    ExpenseAssessmentRepository,
)
from app.persistence.repositories.expense_categories import ExpenseCategoryRepository
from app.persistence.repositories.expense_claims import ExpenseClaimRepository
from app.persistence.repositories.expense_drafts import ExpenseDraftRepository
from app.persistence.repositories.policy_sets import PolicySetRepository
from app.security.authorization import can_assess_expense_draft, can_view_expense_draft
from app.security.principal import Principal

# Broad SQL prefilter before the domain decides; bounds the work per assessment.
_MAX_CANDIDATES = 200


@dataclass(frozen=True)
class RuleResultView:
    rule_id: uuid.UUID
    rule_code: str
    rule_type: str
    result: RuleResult
    reason_code: str
    message: str
    evidence: dict[str, Any]
    approval_level: ApprovalLevel | None


@dataclass(frozen=True)
class DuplicateFindingView:
    # Null when the caller may not see the other draft (another employee's expense).
    candidate_draft_id: uuid.UUID | None
    strength: DuplicateStrength
    signals: list[DuplicateSignal]
    day_difference: int | None


@dataclass(frozen=True)
class AssessmentView:
    assessment_id: uuid.UUID
    draft_id: uuid.UUID
    draft_version: int
    # True when the draft or the active policy set has changed since: assess again.
    stale: bool
    decision: Decision
    reason_codes: list[DecisionReason]
    required_approvals: list[ApprovalLevel]
    policy_set_id: uuid.UUID | None
    policy_set_name: str | None
    policy_set_version: int | None
    policy_status: RuleResult | None
    rule_results: list[RuleResultView]
    duplicates: list[DuplicateFindingView]
    evaluation_date: date
    decision_config_version: str
    duplicate_config_version: str
    created_at: datetime


def _evidence(row: DraftDuplicateRow) -> DuplicateEvidence:
    draft = row.draft
    amount = (
        Money(draft.amount, draft.currency)
        if draft.amount is not None and draft.currency is not None
        else None
    )
    return DuplicateEvidence(
        draft_id=draft.id,
        employee_user_id=draft.employee_user_id,
        merchant=draft.merchant,
        transaction_date=draft.transaction_date,
        amount=amount,
        receipt_sha256=row.receipt_sha256,
        receipt_number=row.receipt_number,
    )


@dataclass(frozen=True)
class RecordedAssessment:
    assessment: ExpenseAssessment
    policy_set: PolicySet | None
    results: list[PolicyRuleResult]
    findings: list[DuplicateFinding]


class ExpenseAssessmentService:
    def __init__(
        self,
        session: Session,
        duplicates: DuplicateDetectionConfig = DEFAULT_DUPLICATE_DETECTION,
        decision: DecisionConfig = DEFAULT_DECISION,
    ) -> None:
        self._session = session
        self._duplicate_config = duplicates
        self._decision_config = decision
        self._drafts = ExpenseDraftRepository(session)
        self._categories = ExpenseCategoryRepository(session)
        self._sets = PolicySetRepository(session)
        self._assessments = ExpenseAssessmentRepository(session)
        self._audit = AuditEventRepository(session)

    def assess(
        self,
        principal: Principal,
        draft_id: uuid.UUID,
        *,
        request_id: str | None,
        now: datetime | None = None,
    ) -> AssessmentView:
        now = now or utcnow()
        draft = self._visible_draft(principal, draft_id)
        if not can_assess_expense_draft(principal, draft.employee_user_id):
            raise AuthorizationError("Only the owner, finance or admin can assess a draft.")
        recorded = self.record(principal, draft, request_id=request_id, now=now)
        self._session.commit()
        return self._view(
            principal,
            draft,
            recorded.assessment,
            recorded.policy_set,
            recorded.results,
            recorded.findings,
        )

    def record(
        self,
        principal: Principal,
        draft: ExpenseDraft,
        *,
        request_id: str | None,
        now: datetime,
    ) -> RecordedAssessment:
        """Assess `draft` inside the caller's transaction (no commit, no authorization check:
        the caller has done both). Used by submission so the claim and its assessment commit
        together."""
        org = draft.organization_id
        today = now.date()

        category = (
            self._categories.get(org, draft.category_id) if draft.category_id is not None else None
        )
        policy_set = self._sets.get_active(org)
        rules = self._sets.rules(org, policy_set.id) if policy_set is not None else []
        context = PolicyContext(
            amount=Money(draft.amount, draft.currency)
            if draft.amount is not None and draft.currency is not None
            else None,
            category_code=category.code if category is not None else None,
            transaction_date=draft.transaction_date,
            today=today,
        )
        policy = (
            evaluate_policy([parse_rule(rule.configuration_json) for rule in rules], context)
            if policy_set is not None
            else None
        )
        outcomes = list(zip(rules, policy.outcomes, strict=True)) if policy is not None else []

        matches = self._find_duplicates(draft)
        result = decide(
            DecisionInput(
                draft_status=DraftStatus(draft.status),
                category_source=CategorySource(draft.category_source)
                if draft.category_source
                else None,
                category_active=category.active if category is not None else None,
                policy=policy,
                duplicates=matches,
            ),
            self._decision_config,
        )

        assessment = ExpenseAssessment(
            id=uuid.uuid4(),
            organization_id=org,
            draft_id=draft.id,
            draft_version=draft.version,
            policy_set_id=policy_set.id if policy_set is not None else None,
            policy_status=policy.status.value if policy is not None else None,
            decision=result.decision.value,
            reason_codes_json=[reason.value for reason in result.reasons],
            required_approvals_json=[level.value for level in result.required_approvals],
            evaluation_date=today,
            decision_config_version=self._decision_config.version,
            duplicate_config_version=self._duplicate_config.version,
            actor_type=ActorType.USER.value,
            actor_id=principal.user_id,
        )
        results = [
            PolicyRuleResult(
                id=uuid.uuid4(),
                organization_id=org,
                assessment_id=assessment.id,
                policy_rule_id=rule.id,
                position=rule.position,
                rule_code=outcome.rule_code,
                rule_type=outcome.rule_type.value,
                result=outcome.result.value,
                reason_code=outcome.reason.value,
                message=outcome.message[:300],
                evidence_json=dict(outcome.evidence),
                approval_level=outcome.approval_level.value if outcome.approval_level else None,
            )
            for rule, outcome in outcomes
        ]
        findings = [
            DuplicateFinding(
                id=uuid.uuid4(),
                organization_id=org,
                assessment_id=assessment.id,
                draft_id=draft.id,
                candidate_draft_id=match.candidate_draft_id,
                position=position,
                strength=match.strength.value,
                signals_json=[signal.value for signal in match.signals],
                day_difference=match.day_difference,
            )
            for position, match in enumerate(matches)
        ]
        self._assessments.add(assessment, results, findings)
        self._audit.append(
            AuditEvent(
                id=uuid.uuid4(),
                organization_id=org,
                actor_type=ActorType.USER.value,
                actor_id=principal.user_id,
                action=AuditAction.EXPENSE_ASSESSED.value,
                entity_type=EntityType.EXPENSE_DRAFT.value,
                entity_id=draft.id,
                request_id=request_id,
                # Codes, IDs and versions only; no amounts or merchant names.
                event_metadata={
                    "assessment_id": str(assessment.id),
                    "draft_version": draft.version,
                    "decision": result.decision.value,
                    "reason_codes": assessment.reason_codes_json,
                    "required_approvals": assessment.required_approvals_json,
                    "policy_set_id": str(policy_set.id) if policy_set else None,
                    "policy_status": assessment.policy_status,
                    "failed_rule_codes": [
                        o.rule_code for _, o in outcomes if o.result is RuleResult.FAIL
                    ],
                    "duplicate_candidate_count": len(findings),
                    "decision_config_version": self._decision_config.version,
                    "duplicate_config_version": self._duplicate_config.version,
                },
            )
        )
        return RecordedAssessment(assessment, policy_set, results, findings)

    def view(
        self, principal: Principal, draft_id: uuid.UUID, assessment_id: uuid.UUID
    ) -> AssessmentView:
        """A specific assessment. No draft-level check: the caller (claims) authorized access
        to it. Duplicate candidates are still shown only if the caller can see them."""
        org = principal.organization_id
        draft = self._drafts.get(org, draft_id)
        assessment = self._assessments.get(org, assessment_id)
        if draft is None or assessment is None or assessment.draft_id != draft.id:
            raise NotFound("Assessment not found.")
        policy_set = (
            self._sets.get(org, assessment.policy_set_id) if assessment.policy_set_id else None
        )
        return self._view(
            principal,
            draft,
            assessment,
            policy_set,
            self._assessments.results(org, assessment.id),
            self._assessments.findings(org, assessment.id),
        )

    def latest(self, principal: Principal, draft_id: uuid.UUID) -> AssessmentView:
        draft = self._visible_draft(principal, draft_id)
        org = draft.organization_id
        assessment = self._assessments.latest(org, draft.id)
        if assessment is None:
            raise AssessmentNotAvailable("This draft has not been assessed yet.")
        policy_set = (
            self._sets.get(org, assessment.policy_set_id) if assessment.policy_set_id else None
        )
        return self._view(
            principal,
            draft,
            assessment,
            policy_set,
            self._assessments.results(org, assessment.id),
            self._assessments.findings(org, assessment.id),
        )

    def _find_duplicates(self, draft: ExpenseDraft) -> tuple[DuplicateMatch, ...]:
        org = draft.organization_id
        subject = self._assessments.duplicate_evidence(org, draft)
        if subject is None:
            raise RuntimeError(f"Draft {draft.id} has no receipt or extraction.")
        candidates = self._assessments.duplicate_candidates(
            org,
            subject,
            near_date_window_days=self._duplicate_config.near_date_window_days,
            limit=_MAX_CANDIDATES,
        )
        return find_duplicates(
            _evidence(subject), [_evidence(row) for row in candidates], self._duplicate_config
        )

    def _visible_draft(self, principal: Principal, draft_id: uuid.UUID) -> ExpenseDraft:
        from app.services.expense_drafts import visible_to

        draft = self._drafts.get(principal.organization_id, draft_id)
        if draft is None or not visible_to(principal, draft, ExpenseClaimRepository(self._session)):
            raise NotFound("Expense draft not found.")
        return draft

    def _view(
        self,
        principal: Principal,
        draft: ExpenseDraft,
        assessment: ExpenseAssessment,
        policy_set: PolicySet | None,
        results: Sequence[PolicyRuleResult],
        findings: Sequence[DuplicateFinding],
    ) -> AssessmentView:
        org = draft.organization_id
        candidates = self._assessments.drafts(org, [f.candidate_draft_id for f in findings])
        active = self._sets.get_active(org)
        active_id = active.id if active is not None else None

        def visible(candidate_id: uuid.UUID) -> uuid.UUID | None:
            candidate = candidates.get(candidate_id)
            if candidate is None or not can_view_expense_draft(
                principal, candidate.employee_user_id
            ):
                return None
            return candidate_id

        return AssessmentView(
            assessment_id=assessment.id,
            draft_id=draft.id,
            draft_version=assessment.draft_version,
            stale=assessment.draft_version != draft.version
            or assessment.policy_set_id != active_id,
            decision=Decision(assessment.decision),
            reason_codes=[DecisionReason(code) for code in assessment.reason_codes_json],
            required_approvals=[
                ApprovalLevel(level) for level in assessment.required_approvals_json
            ],
            policy_set_id=assessment.policy_set_id,
            policy_set_name=policy_set.name if policy_set else None,
            policy_set_version=policy_set.version if policy_set else None,
            policy_status=RuleResult(assessment.policy_status)
            if assessment.policy_status
            else None,
            rule_results=[
                RuleResultView(
                    rule_id=row.policy_rule_id,
                    rule_code=row.rule_code,
                    rule_type=row.rule_type,
                    result=RuleResult(row.result),
                    reason_code=row.reason_code,
                    message=row.message,
                    evidence=dict(row.evidence_json),
                    approval_level=ApprovalLevel(row.approval_level)
                    if row.approval_level
                    else None,
                )
                for row in results
            ],
            duplicates=[
                DuplicateFindingView(
                    candidate_draft_id=visible(row.candidate_draft_id),
                    strength=DuplicateStrength(row.strength),
                    signals=[DuplicateSignal(signal) for signal in row.signals_json],
                    day_difference=row.day_difference,
                )
                for row in findings
            ],
            evaluation_date=assessment.evaluation_date,
            decision_config_version=assessment.decision_config_version,
            duplicate_config_version=assessment.duplicate_config_version,
            created_at=assessment.created_at,
        )
