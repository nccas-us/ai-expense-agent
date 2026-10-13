import uuid
from collections.abc import Sequence

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.domain.policies.sets import PolicySetStatus
from app.persistence.models import PolicyRule, PolicySet


class PolicySetRepository:
    """Policy sets and their rules. Rules are insert-only. Every query takes organization_id."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def lock_organization(self, organization_id: uuid.UUID) -> None:
        """Serialize policy administration within one organization until the transaction ends:
        version numbering and the single-ACTIVE switch-over both read-then-write."""
        self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"policy_sets:{organization_id}"},
        )

    def add(self, policy_set: PolicySet) -> None:
        self._session.add(policy_set)

    def add_rule(self, rule: PolicyRule) -> None:
        self._session.add(rule)

    def get(
        self, organization_id: uuid.UUID, policy_set_id: uuid.UUID, *, for_update: bool = False
    ) -> PolicySet | None:
        query = select(PolicySet).where(
            PolicySet.organization_id == organization_id, PolicySet.id == policy_set_id
        )
        if for_update:
            query = query.with_for_update()
        return self._session.scalar(query)

    def get_active(self, organization_id: uuid.UUID) -> PolicySet | None:
        return self._session.scalar(
            select(PolicySet).where(
                PolicySet.organization_id == organization_id,
                PolicySet.status == PolicySetStatus.ACTIVE.value,
            )
        )

    def list(self, organization_id: uuid.UUID) -> Sequence[PolicySet]:
        return self._session.scalars(
            select(PolicySet)
            .where(PolicySet.organization_id == organization_id)
            .order_by(PolicySet.name, PolicySet.version.desc())
        ).all()

    def next_version(self, organization_id: uuid.UUID, name: str) -> int:
        current = self._session.scalar(
            select(func.max(PolicySet.version)).where(
                PolicySet.organization_id == organization_id, PolicySet.name == name
            )
        )
        return (current or 0) + 1

    def rules(self, organization_id: uuid.UUID, policy_set_id: uuid.UUID) -> Sequence[PolicyRule]:
        return self._session.scalars(
            select(PolicyRule)
            .where(
                PolicyRule.organization_id == organization_id,
                PolicyRule.policy_set_id == policy_set_id,
            )
            .order_by(PolicyRule.position)
        ).all()

    def rule_counts(self, organization_id: uuid.UUID) -> dict[uuid.UUID, int]:
        rows = self._session.execute(
            select(PolicyRule.policy_set_id, func.count())
            .where(PolicyRule.organization_id == organization_id)
            .group_by(PolicyRule.policy_set_id)
        ).all()
        return {set_id: count for set_id, count in rows}
