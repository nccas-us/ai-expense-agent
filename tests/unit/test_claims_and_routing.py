import uuid
from typing import Any

import pytest

from app.domain.approvals.routing import next_step, plan_approvals
from app.domain.expenses.claims import ClaimStatus, can_transition, draft_editable
from app.domain.expenses.decisions import Decision
from app.domain.policies.rules import ApprovalLevel
from app.security.authorization import can_act_on_approval
from app.security.principal import Principal, Role

M, F = ApprovalLevel.MANAGER, ApprovalLevel.FINANCE


class TestRouting:
    @pytest.mark.parametrize(
        ("decision", "required", "plan"),
        [
            # No auto-approval: even a clean AUTO_PROCESS claim needs its manager.
            (Decision.AUTO_PROCESS, [], (M,)),
            (Decision.REVIEW, [], (M,)),
            (Decision.REVIEW, [M], (M,)),
            (Decision.REVIEW, [F], (M, F)),
            (Decision.REVIEW, [F, M], (M, F)),
            # A rejection recommendation always reaches finance.
            (Decision.REJECT_RECOMMENDATION, [], (M, F)),
        ],
    )
    def test_plan(
        self, decision: Decision, required: list[ApprovalLevel], plan: tuple[ApprovalLevel, ...]
    ) -> None:
        assert plan_approvals(decision, required) == plan

    def test_next_step(self) -> None:
        assert next_step((M, F), 1) == (2, F)
        assert next_step((M, F), 2) is None
        assert next_step((M,), 1) is None


class TestLifecycle:
    @pytest.mark.parametrize(
        ("current", "target", "allowed"),
        [
            (ClaimStatus.DRAFT, ClaimStatus.PENDING_APPROVAL, True),
            (ClaimStatus.DRAFT, ClaimStatus.APPROVED, False),
            (ClaimStatus.NEEDS_INFO, ClaimStatus.DRAFT, False),
            (ClaimStatus.PENDING_APPROVAL, ClaimStatus.APPROVED, True),
            (ClaimStatus.PENDING_APPROVAL, ClaimStatus.REJECTED, True),
            (ClaimStatus.PENDING_APPROVAL, ClaimStatus.NEEDS_INFO, True),
            (ClaimStatus.NEEDS_INFO, ClaimStatus.PENDING_APPROVAL, True),
            (ClaimStatus.NEEDS_INFO, ClaimStatus.APPROVED, False),
            (ClaimStatus.APPROVED, ClaimStatus.REJECTED, False),
            (ClaimStatus.APPROVED, ClaimStatus.PENDING_APPROVAL, False),
            (ClaimStatus.REJECTED, ClaimStatus.PENDING_APPROVAL, False),
            (ClaimStatus.APPROVED, ClaimStatus.EXPORT_PENDING, True),
            (ClaimStatus.EXPORT_PENDING, ClaimStatus.EXPORTED, True),
            (ClaimStatus.EXPORT_PENDING, ClaimStatus.EXPORT_FAILED, True),
            (ClaimStatus.EXPORT_FAILED, ClaimStatus.EXPORT_PENDING, True),  # retry
            (ClaimStatus.EXPORTED, ClaimStatus.EXPORT_PENDING, False),  # never twice
            (ClaimStatus.REJECTED, ClaimStatus.EXPORT_PENDING, False),
            (ClaimStatus.PENDING_APPROVAL, ClaimStatus.EXPORT_PENDING, False),
        ],
    )
    def test_transitions(self, current: ClaimStatus, target: ClaimStatus, allowed: bool) -> None:
        assert can_transition(current, target) is allowed

    @pytest.mark.parametrize(
        ("status", "editable"),
        [
            (None, True),
            (ClaimStatus.DRAFT, True),
            (ClaimStatus.NEEDS_INFO, True),
            (ClaimStatus.PENDING_APPROVAL, False),
            (ClaimStatus.APPROVED, False),
            (ClaimStatus.REJECTED, False),
            (ClaimStatus.EXPORT_PENDING, False),
            (ClaimStatus.EXPORTED, False),
            (ClaimStatus.EXPORT_FAILED, False),
        ],
    )
    def test_draft_editable(self, status: ClaimStatus | None, editable: bool) -> None:
        assert draft_editable(status) is editable


ORG = uuid.uuid4()
EMPLOYEE = uuid.uuid4()
MANAGER = uuid.uuid4()


def principal(user_id: uuid.UUID, *roles: Role) -> Principal:
    return Principal(user_id=user_id, organization_id=ORG, roles=frozenset(roles))


class TestApprovalAuthority:
    def test_assigned_manager_with_approver_role(self) -> None:
        kwargs: dict[str, Any] = {
            "employee_user_id": EMPLOYEE,
            "approver_user_id": MANAGER,
            "approver_role": None,
        }
        assert can_act_on_approval(principal(MANAGER, Role.APPROVER), **kwargs)
        # The assignment alone isn't enough: the identity provider must grant the role.
        assert not can_act_on_approval(principal(MANAGER, Role.EMPLOYEE), **kwargs)
        # The role alone isn't enough either.
        assert not can_act_on_approval(principal(uuid.uuid4(), Role.APPROVER), **kwargs)
        assert not can_act_on_approval(principal(uuid.uuid4(), Role.ADMIN, Role.FINANCE), **kwargs)

    def test_finance_pool(self) -> None:
        kwargs: dict[str, Any] = {
            "employee_user_id": EMPLOYEE,
            "approver_user_id": None,
            "approver_role": "FINANCE",
        }
        assert can_act_on_approval(principal(uuid.uuid4(), Role.FINANCE), **kwargs)
        assert not can_act_on_approval(principal(uuid.uuid4(), Role.APPROVER), **kwargs)
        assert not can_act_on_approval(principal(uuid.uuid4(), Role.ADMIN), **kwargs)

    def test_nobody_acts_on_their_own_claim(self) -> None:
        own = principal(EMPLOYEE, Role.EMPLOYEE, Role.APPROVER, Role.FINANCE)
        assert not can_act_on_approval(
            own, employee_user_id=EMPLOYEE, approver_user_id=None, approver_role="FINANCE"
        )
        assert not can_act_on_approval(
            own, employee_user_id=EMPLOYEE, approver_user_id=EMPLOYEE, approver_role=None
        )
