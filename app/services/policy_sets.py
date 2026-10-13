"""Policy set administration (Phase 4, ADR-014).

A policy set is created complete (all its rules at once) as a new DRAFT version and never
edited afterwards; changing policy means creating the next version and activating it.
Activation is explicit, audited, and checked against the organization's categories. Exactly
one set per organization is ACTIVE at a time: activating one retires the previous one in the
same transaction.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.domain.audit.events import ActorType, AuditAction, EntityType
from app.domain.errors import AuthorizationError, InvalidInput, NotFound, PolicySetInvalid
from app.domain.policies.rules import (
    MAX_RULES_PER_SET,
    PolicyRuleConfig,
    parse_rule,
    referenced_categories,
    rule_json,
)
from app.domain.policies.sets import PolicySetStatus
from app.persistence.db import utcnow
from app.persistence.models import AuditEvent, PolicyRule, PolicySet
from app.persistence.repositories.audit_events import AuditEventRepository
from app.persistence.repositories.expense_categories import ExpenseCategoryRepository
from app.persistence.repositories.policy_sets import PolicySetRepository
from app.security.authorization import can_manage_policy_sets, can_view_policy_sets
from app.security.principal import Principal


@dataclass(frozen=True)
class PolicyRuleView:
    rule_id: uuid.UUID
    position: int
    rule_code: str
    rule_type: str
    configuration: dict[str, Any]


@dataclass(frozen=True)
class PolicySetView:
    policy_set_id: uuid.UUID
    name: str
    version: int
    description: str | None
    status: PolicySetStatus
    rule_count: int
    created_by_user_id: uuid.UUID
    activated_at: datetime | None
    retired_at: datetime | None
    created_at: datetime
    # Only on single-set reads.
    rules: list[PolicyRuleView] | None = None


@dataclass(frozen=True)
class ValidationProblem:
    rule_code: str
    code: str
    message: str


@dataclass(frozen=True)
class ValidationReport:
    valid: bool
    problems: list[ValidationProblem]


class PolicySetService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._sets = PolicySetRepository(session)
        self._categories = ExpenseCategoryRepository(session)
        self._audit = AuditEventRepository(session)

    def list(self, principal: Principal) -> list[PolicySetView]:
        self._require_reader(principal)
        org = principal.organization_id
        counts = self._sets.rule_counts(org)
        return [_view(row, counts.get(row.id, 0)) for row in self._sets.list(org)]

    def get(self, principal: Principal, policy_set_id: uuid.UUID) -> PolicySetView:
        self._require_reader(principal)
        policy_set = self._get(principal, policy_set_id)
        rules = self._sets.rules(principal.organization_id, policy_set.id)
        return _view(policy_set, len(rules), rules)

    def create(
        self,
        principal: Principal,
        *,
        name: str,
        description: str | None,
        rules: Sequence[PolicyRuleConfig],
        request_id: str | None,
    ) -> PolicySetView:
        self._require_manager(principal)
        if not 1 <= len(rules) <= MAX_RULES_PER_SET:
            raise InvalidInput(f"A policy set has 1 to {MAX_RULES_PER_SET} rules.")
        codes = [rule.rule_code for rule in rules]
        if len(set(codes)) != len(codes):
            raise InvalidInput("Rule codes must be unique within a policy set.")
        org = principal.organization_id
        self._sets.lock_organization(org)
        policy_set = PolicySet(
            id=uuid.uuid4(),
            organization_id=org,
            name=name,
            version=self._sets.next_version(org, name),
            description=description,
            status=PolicySetStatus.DRAFT.value,
            created_by_user_id=principal.user_id,
        )
        self._sets.add(policy_set)
        self._session.flush()
        stored = [
            PolicyRule(
                id=uuid.uuid4(),
                organization_id=org,
                policy_set_id=policy_set.id,
                position=position,
                rule_code=rule.rule_code,
                rule_type=rule.rule_type,
                configuration_json=rule_json(rule),
            )
            for position, rule in enumerate(rules)
        ]
        for row in stored:
            self._sets.add_rule(row)
        self._append(
            principal,
            AuditAction.POLICY_SET_CREATED,
            policy_set,
            request_id,
            {
                "name": name,
                "version": policy_set.version,
                "rule_codes": codes,
                "rule_types": sorted({rule.rule_type for rule in rules}),
            },
        )
        self._session.commit()
        return _view(policy_set, len(stored), stored)

    def validate(self, principal: Principal, policy_set_id: uuid.UUID) -> ValidationReport:
        self._require_manager(principal)
        policy_set = self._get(principal, policy_set_id)
        return self._validate(policy_set)

    def activate(
        self,
        principal: Principal,
        policy_set_id: uuid.UUID,
        *,
        request_id: str | None,
        now: datetime | None = None,
    ) -> PolicySetView:
        """Idempotent: activating the active set changes nothing."""
        self._require_manager(principal)
        org = principal.organization_id
        self._sets.lock_organization(org)
        policy_set = self._get(principal, policy_set_id, for_update=True)
        if policy_set.status == PolicySetStatus.ACTIVE.value:
            return self._detail(policy_set)
        report = self._validate(policy_set)
        if not report.valid:
            raise PolicySetInvalid(
                "The policy set has problems that block activation.",
                details={"errors": [problem.__dict__ for problem in report.problems]},
            )
        now = now or utcnow()
        previous = self._sets.get_active(org)
        if previous is not None:
            previous.status = PolicySetStatus.RETIRED.value
            previous.retired_at = now
            self._append(
                principal,
                AuditAction.POLICY_SET_RETIRED,
                previous,
                request_id,
                {"name": previous.name, "version": previous.version},
            )
            # The partial unique index allows one ACTIVE row; retire before activating.
            self._session.flush()
        policy_set.status = PolicySetStatus.ACTIVE.value
        policy_set.activated_at = now
        policy_set.activated_by_user_id = principal.user_id
        policy_set.retired_at = None
        self._append(
            principal,
            AuditAction.POLICY_SET_ACTIVATED,
            policy_set,
            request_id,
            {
                "name": policy_set.name,
                "version": policy_set.version,
                "previous_policy_set_id": str(previous.id) if previous else None,
            },
        )
        self._session.commit()
        return self._detail(policy_set)

    def _validate(self, policy_set: PolicySet) -> ValidationReport:
        """Checks that depend on the organization's current data (the rule schemas were already
        enforced at creation): every referenced category code must exist. Inactive categories
        are fine; a rule may keep covering a category that's being phased out."""
        org = policy_set.organization_id
        known = {category.code for category in self._categories.list_categories(org)}
        problems: list[ValidationProblem] = []
        for row in self._sets.rules(org, policy_set.id):
            rule = parse_rule(row.configuration_json)
            for code in referenced_categories(rule):
                if code not in known:
                    problems.append(
                        ValidationProblem(
                            rule.rule_code,
                            "UNKNOWN_CATEGORY",
                            f"Category {code} does not exist in this organization.",
                        )
                    )
        return ValidationReport(valid=not problems, problems=problems)

    def _detail(self, policy_set: PolicySet) -> PolicySetView:
        rules = self._sets.rules(policy_set.organization_id, policy_set.id)
        return _view(policy_set, len(rules), rules)

    def _get(
        self, principal: Principal, policy_set_id: uuid.UUID, *, for_update: bool = False
    ) -> PolicySet:
        policy_set = self._sets.get(principal.organization_id, policy_set_id, for_update=for_update)
        if policy_set is None:
            raise NotFound("Policy set not found.")
        return policy_set

    def _require_manager(self, principal: Principal) -> None:
        if not can_manage_policy_sets(principal):
            raise AuthorizationError("Only administrators can change policy sets.")

    def _require_reader(self, principal: Principal) -> None:
        if not can_view_policy_sets(principal):
            raise AuthorizationError("Policy sets are visible to admin, finance and audit.")

    def _append(
        self,
        principal: Principal,
        action: AuditAction,
        policy_set: PolicySet,
        request_id: str | None,
        metadata: dict[str, Any],
    ) -> None:
        self._audit.append(
            AuditEvent(
                id=uuid.uuid4(),
                organization_id=principal.organization_id,
                actor_type=ActorType.USER.value,
                actor_id=principal.user_id,
                action=action.value,
                entity_type=EntityType.POLICY_SET.value,
                entity_id=policy_set.id,
                request_id=request_id,
                event_metadata=metadata,
            )
        )


def _view(
    row: PolicySet, rule_count: int, rules: Sequence[PolicyRule] | None = None
) -> PolicySetView:
    return PolicySetView(
        policy_set_id=row.id,
        name=row.name,
        version=row.version,
        description=row.description,
        status=PolicySetStatus(row.status),
        rule_count=rule_count,
        created_by_user_id=row.created_by_user_id,
        activated_at=row.activated_at,
        retired_at=row.retired_at,
        created_at=row.created_at,
        rules=[
            PolicyRuleView(
                rule_id=rule.id,
                position=rule.position,
                rule_code=rule.rule_code,
                rule_type=rule.rule_type,
                configuration=dict(rule.configuration_json),
            )
            for rule in rules
        ]
        if rules is not None
        else None,
    )
