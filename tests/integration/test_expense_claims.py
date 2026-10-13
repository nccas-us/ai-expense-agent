"""Claims and human approval end to end against PostgreSQL: submission, routing, approver
actions, reassignment, access control, evidence and notifications. No network."""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.domain.approvals.notifications import NotificationStatus
from app.integrations.notifications.base import Notification, NotificationDeliveryError
from app.integrations.notifications.log import LogNotifier
from app.persistence.db import create_session_factory
from app.persistence.models import (
    ApprovalRequest,
    AuditEvent,
    ExpenseAssessment,
    ExpenseClaim,
    NotificationOutbox,
)
from app.services.notifications import (
    DeliveryOutcome,
    NotificationDispatcher,
    NotificationPolicy,
)
from tests.conftest import (
    ADMIN_A,
    ADMIN_B,
    APPROVER_A2,
    APPROVER_FINANCE_A,
    APPROVER_ONLY_A,
    AUDITOR_A,
    EMPLOYEE_A,
    EMPLOYEE_A2,
    EMPLOYEE_B,
    FINANCE_A,
    TestIdentity,
)
from tests.fixtures.drafts import AssessmentHarness, FakeClock

pytestmark = pytest.mark.postgres

NO_GIFTS: dict[str, Any] = {
    "rule_type": "DISALLOWED_CATEGORY",
    "rule_code": "no-gifts",
    "category_codes": ["GIFTS"],
}
FINANCE_OVER_40: dict[str, Any] = {
    "rule_type": "APPROVAL_THRESHOLD",
    "rule_code": "finance-40",
    "approval_level": "FINANCE",
    "limits": {"USD": "40.00"},
}


class ClaimHarness(AssessmentHarness):
    categories: dict[str, uuid.UUID]

    def dispatcher(self, notifier: Any, policy: NotificationPolicy | None = None) -> Any:
        # Outbox rows are stamped with the real clock; start the fake one just after them.
        self.clock.now = datetime.now(UTC) + timedelta(seconds=1)
        return NotificationDispatcher(
            create_session_factory(self.engine),
            notifier,
            policy or NotificationPolicy(),
            clock=self.clock,
        )

    def assign(
        self, employee: TestIdentity, approver: TestIdentity, who: TestIdentity = ADMIN_A
    ) -> Response:
        response: Response = self.client.put(
            f"/api/v1/approver-assignments/{employee.identity.user_id}",
            json={"approver_user_id": str(approver.identity.user_id)},
            headers=who.headers,
        )
        return response

    def submit(self, draft_id: uuid.UUID, who: TestIdentity = EMPLOYEE_A) -> Response:
        response: Response = self.client.post(
            f"/api/v1/expense-drafts/{draft_id}/submit", headers=who.headers
        )
        return response

    def submitted(
        self, category: str = "MEALS", who: TestIdentity = EMPLOYEE_A, **kw: Any
    ) -> dict[str, Any]:
        draft_id = self.ready_draft(self.categories[category], who, **kw)
        response = self.submit(draft_id, who)
        assert response.status_code == 201, response.text
        body: dict[str, Any] = response.json()
        return body

    def act(
        self,
        request_id: str,
        action: str,
        who: TestIdentity,
        body: dict[str, Any] | None = None,
    ) -> Response:
        if body is None:
            body = {"reject": {"reason_code": "NOT_BUSINESS_RELATED"}}.get(action, {})
            if action == "request-info":
                body = {"question": "Which client was this for?"}
        response: Response = self.client.post(
            f"/api/v1/approval-requests/{request_id}/{action}", json=body, headers=who.headers
        )
        return response

    def claim(self, claim_id: str, who: TestIdentity = EMPLOYEE_A) -> Response:
        response: Response = self.client.get(f"/api/v1/claims/{claim_id}", headers=who.headers)
        return response

    def inbox(self, who: TestIdentity) -> list[dict[str, Any]]:
        response = self.client.get("/api/v1/approvals/inbox", headers=who.headers)
        assert response.status_code == 200, response.text
        items: list[dict[str, Any]] = response.json()
        return items

    def count(self, model: type[Any]) -> int:
        with Session(self.engine) as session:
            return int(session.scalar(select(func.count()).select_from(model)) or 0)

    def outbox(self) -> list[NotificationOutbox]:
        with Session(self.engine) as session:
            return list(
                session.scalars(
                    select(NotificationOutbox).order_by(
                        NotificationOutbox.created_at, NotificationOutbox.id
                    )
                )
            )

    def claim_events(self, claim_id: str) -> list[AuditEvent]:
        with Session(self.engine) as session:
            return list(
                session.scalars(
                    select(AuditEvent)
                    .where(AuditEvent.entity_id == uuid.UUID(claim_id))
                    .order_by(AuditEvent.created_at, AuditEvent.id)
                )
            )


@pytest.fixture
def h(api_client: TestClient, db_engine: Engine, storage_root: Path) -> ClaimHarness:
    harness = ClaimHarness(api_client, db_engine, storage_root, FakeClock())
    harness.categories = harness.setup()
    assert harness.assign(EMPLOYEE_A, APPROVER_ONLY_A).status_code == 200
    return harness


def pending(claim: dict[str, Any]) -> dict[str, Any]:
    steps: list[dict[str, Any]] = [s for s in claim["approvals"] if s["status"] == "PENDING"]
    [step] = steps
    return step


def error_code(response: Response) -> str:
    code: str = response.json()["error"]["code"]
    return code


class TestSubmit:
    def test_submission_creates_a_pending_claim(self, h: ClaimHarness) -> None:
        h.policy(NO_GIFTS)
        draft_id = h.ready_draft(h.categories["MEALS"])

        response = h.submit(draft_id)

        assert response.status_code == 201, response.text
        claim = response.json()
        assert (claim["status"], claim["submission_number"], claim["approval_plan"]) == (
            "PENDING_APPROVAL",
            1,
            ["MANAGER"],
        )
        assert (claim["merchant"], claim["amount"], claim["business_purpose"]) == (
            "Acme Bistro",
            {"amount": "48.27", "currency": "USD"},
            "Client lunch",
        )
        assert claim["assessment"]["decision"] == "AUTO_PROCESS"
        step = pending(claim)
        assert (step["level"], step["approver_user_id"], step["sequence"]) == (
            "MANAGER",
            str(APPROVER_ONLY_A.identity.user_id),
            1,
        )
        assert step["assessment_id"] == claim["assessment"]["assessment_id"]
        draft = h.draft(draft_id)
        assert (draft["claim_id"], draft["claim_status"]) == (claim["claim_id"], "PENDING_APPROVAL")
        assert sorted(e.action for e in h.claim_events(claim["claim_id"])) == [
            "APPROVAL_REQUESTED",
            "EXPENSE_CLAIM_SUBMITTED",
        ]
        [note] = h.outbox()
        assert (note.event_type, note.recipient_user_id, note.status) == (
            "APPROVAL_REQUESTED",
            APPROVER_ONLY_A.identity.user_id,
            "PENDING",
        )

    def test_submission_is_idempotent(self, h: ClaimHarness) -> None:
        draft_id = h.ready_draft(h.categories["MEALS"])
        first = h.submit(draft_id).json()
        again = h.submit(draft_id)
        assert again.status_code == 200
        assert again.json() == first
        assert (h.count(ExpenseClaim), h.count(ApprovalRequest), h.count(ExpenseAssessment)) == (
            1,
            1,
            1,
        )

    def test_incomplete_draft_cannot_be_submitted(self, h: ClaimHarness) -> None:
        draft_id = h.extract()
        response = h.submit(draft_id)
        assert (response.status_code, error_code(response)) == (422, "DRAFT_NOT_READY")
        assert response.json()["error"]["details"]["issue_codes"] == ["MISSING_REQUIRED_FIELD"]
        assert h.count(ExpenseClaim) == 0

    def test_unroutable_claim_is_refused_and_nothing_is_written(self, h: ClaimHarness) -> None:
        draft_id = h.ready_draft(h.categories["MEALS"], EMPLOYEE_A2)
        response = h.submit(draft_id, EMPLOYEE_A2)
        assert (response.status_code, error_code(response)) == (422, "APPROVER_NOT_CONFIGURED")
        assert (h.count(ExpenseClaim), h.count(ExpenseAssessment)) == (0, 0)

    def test_only_the_owner_submits(self, h: ClaimHarness) -> None:
        draft_id = h.ready_draft(h.categories["MEALS"])
        assert h.submit(draft_id, FINANCE_A).status_code == 403
        assert h.submit(draft_id, EMPLOYEE_A2).status_code == 404
        assert h.submit(draft_id, EMPLOYEE_B).status_code == 404

    def test_submitted_draft_is_locked(self, h: ClaimHarness) -> None:
        draft_id = h.ready_draft(h.categories["MEALS"])
        claim_id = h.submit(draft_id).json()["claim_id"]
        response = h.patch(draft_id, {"business_purpose": "Changed after submitting"})
        assert (response.status_code, error_code(response)) == (409, "DRAFT_LOCKED")
        assert response.json()["error"]["details"]["claim_id"] == claim_id

    @pytest.mark.parametrize(
        ("rule", "category"), [(NO_GIFTS, "GIFTS"), (FINANCE_OVER_40, "MEALS")]
    )
    def test_finance_step_when_policy_requires_it(
        self, h: ClaimHarness, rule: dict[str, Any], category: str
    ) -> None:
        h.policy(rule)
        claim = h.submitted(category)
        assert claim["approval_plan"] == ["MANAGER", "FINANCE"]
        # Steps open one at a time: finance only sees it after the manager approves.
        assert [step["level"] for step in claim["approvals"]] == ["MANAGER"]


class TestApprove:
    def test_single_step_approval(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        assert [i["claim_id"] for i in h.inbox(APPROVER_ONLY_A)] == [claim["claim_id"]]

        response = h.act(
            pending(claim)["approval_request_id"],
            "approve",
            APPROVER_ONLY_A,
            {"comment": "Customer lunch, fine."},
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["status"], body["decided_at"] is not None) == ("APPROVED", True)
        [step] = body["approvals"]
        assert (step["status"], step["completed_by_user_id"]) == (
            "APPROVED",
            str(APPROVER_ONLY_A.identity.user_id),
        )
        assert [(a["action"], a["comment"]) for a in step["actions"]] == [
            ("APPROVE", "Customer lunch, fine.")
        ]
        assert h.inbox(APPROVER_ONLY_A) == []
        assert h.outbox()[-1].event_type == "CLAIM_APPROVED"
        assert h.outbox()[-1].recipient_user_id == EMPLOYEE_A.identity.user_id
        # Events of one transaction can share a timestamp, so compare them unordered.
        assert sorted(e.action for e in h.claim_events(claim["claim_id"])) == [
            "APPROVAL_APPROVED",
            "APPROVAL_REQUESTED",
            "EXPENSE_CLAIM_APPROVED",
            "EXPENSE_CLAIM_SUBMITTED",
        ]

    def test_two_step_approval_goes_through_the_finance_pool(self, h: ClaimHarness) -> None:
        h.policy(FINANCE_OVER_40)
        claim = h.submitted()
        after_manager = h.act(pending(claim)["approval_request_id"], "approve", APPROVER_ONLY_A)
        body = after_manager.json()
        assert body["status"] == "PENDING_APPROVAL"
        step = pending(body)
        assert (
            step["level"],
            step["approver_role"],
            step["approver_user_id"],
            step["sequence"],
        ) == (
            "FINANCE",
            "FINANCE",
            None,
            2,
        )
        assert [i["level"] for i in h.inbox(FINANCE_A)] == ["FINANCE"]
        assert h.inbox(APPROVER_ONLY_A) == []

        done = h.act(step["approval_request_id"], "approve", FINANCE_A).json()
        assert done["status"] == "APPROVED"
        assert [s["status"] for s in done["approvals"]] == ["APPROVED", "APPROVED"]

    def test_one_person_cannot_fill_two_steps(self, h: ClaimHarness) -> None:
        h.policy(FINANCE_OVER_40)
        h.assign(EMPLOYEE_A, APPROVER_FINANCE_A)
        claim = h.submitted()
        body = h.act(pending(claim)["approval_request_id"], "approve", APPROVER_FINANCE_A).json()
        response = h.act(pending(body)["approval_request_id"], "approve", APPROVER_FINANCE_A)
        assert (response.status_code, error_code(response)) == (403, "FORBIDDEN")
        assert h.act(pending(body)["approval_request_id"], "approve", FINANCE_A).status_code == 200

    def test_finance_cannot_approve_their_own_claim(self, h: ClaimHarness) -> None:
        h.policy(FINANCE_OVER_40)
        h.assign(FINANCE_A, APPROVER_ONLY_A)
        claim = h.submitted(who=FINANCE_A)
        body = h.act(pending(claim)["approval_request_id"], "approve", APPROVER_ONLY_A).json()
        assert h.inbox(FINANCE_A) == []  # their own claim never shows up for them
        response = h.act(pending(body)["approval_request_id"], "approve", FINANCE_A)
        assert (response.status_code, error_code(response)) == (403, "FORBIDDEN")

    @pytest.mark.parametrize(
        ("who", "expected"),
        [
            (EMPLOYEE_A, 403),  # the owner can see the claim but not approve it
            (AUDITOR_A, 403),
            (ADMIN_A, 403),  # configuration rights are not approval authority
            (APPROVER_A2, 404),  # an approver who was never assigned can't even see it
            (EMPLOYEE_A2, 404),
            (ADMIN_B, 404),
        ],
    )
    def test_only_the_assigned_approver_acts(
        self, h: ClaimHarness, who: TestIdentity, expected: int
    ) -> None:
        claim = h.submitted()
        response = h.act(pending(claim)["approval_request_id"], "approve", who)
        assert response.status_code == expected
        assert h.claim(claim["claim_id"]).json()["status"] == "PENDING_APPROVAL"

    def test_retry_is_idempotent_and_a_different_action_conflicts(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        request_id = pending(claim)["approval_request_id"]
        first = h.act(request_id, "approve", APPROVER_ONLY_A)
        again = h.act(request_id, "approve", APPROVER_ONLY_A)
        assert again.status_code == 200
        assert again.json() == first.json()
        conflict = h.act(request_id, "reject", APPROVER_ONLY_A)
        assert (conflict.status_code, error_code(conflict)) == (409, "INVALID_STATE_TRANSITION")
        assert conflict.json()["error"]["details"] == {"status": "APPROVED"}


class TestRejectAndRequestInfo:
    def test_reject_needs_a_reason_and_is_final(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        request_id = pending(claim)["approval_request_id"]
        missing = h.act(request_id, "reject", APPROVER_ONLY_A, {"comment": "no"})
        assert (missing.status_code, error_code(missing)) == (422, "VALIDATION_ERROR")

        body = h.act(
            request_id,
            "reject",
            APPROVER_ONLY_A,
            {"reason_code": "NOT_BUSINESS_RELATED", "comment": "Personal dinner."},
        ).json()
        assert (body["status"], body["approvals"][0]["status"]) == ("REJECTED", "REJECTED")
        assert body["approvals"][0]["actions"][0]["reason_code"] == "NOT_BUSINESS_RELATED"
        assert h.outbox()[-1].event_type == "CLAIM_REJECTED"
        # Final: resubmitting returns the rejected claim; the draft stays locked.
        assert h.submit(uuid.UUID(body["draft_id"])).json()["status"] == "REJECTED"
        assert h.patch(uuid.UUID(body["draft_id"]), {"project_code": "X"}).status_code == 409

    def test_question_reopens_the_draft_until_resubmitted(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        draft_id = uuid.UUID(claim["draft_id"])
        body = h.act(pending(claim)["approval_request_id"], "request-info", APPROVER_ONLY_A).json()
        assert body["status"] == "NEEDS_INFO"
        question = body["approvals"][0]["actions"][0]
        assert (question["action"], question["comment"]) == (
            "REQUEST_INFO",
            "Which client was this for?",
        )
        assert h.outbox()[-1].event_type == "INFO_REQUESTED"
        assert h.inbox(APPROVER_ONLY_A) == []

        assert h.patch(draft_id, {"client_name": "Globex"}).status_code == 200
        response = h.submit(draft_id)
        assert response.status_code == 201
        resubmitted = response.json()
        assert (resubmitted["status"], resubmitted["submission_number"]) == ("PENDING_APPROVAL", 2)
        assert resubmitted["client_name"] == "Globex"
        assert resubmitted["assessment"]["assessment_id"] != claim["assessment"]["assessment_id"]
        assert [(s["submission_number"], s["status"]) for s in resubmitted["approvals"]] == [
            (1, "INFO_REQUESTED"),
            (2, "PENDING"),
        ]
        assert h.patch(draft_id, {"client_name": "Initech"}).status_code == 409

    def test_blank_question_is_rejected(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        response = h.act(
            pending(claim)["approval_request_id"],
            "request-info",
            APPROVER_ONLY_A,
            {"question": "  "},
        )
        assert response.status_code == 422

    def test_comments_mask_card_numbers(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        body = h.act(
            pending(claim)["approval_request_id"],
            "approve",
            APPROVER_ONLY_A,
            {"comment": "Paid with 4111 1111 1111 1111"},
        ).json()
        assert body["approvals"][0]["actions"][0]["comment"] == "Paid with ****1111"


class TestReassignment:
    def test_new_approver_takes_over_open_steps(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        old_request = pending(claim)["approval_request_id"]

        response = h.assign(EMPLOYEE_A, APPROVER_A2)

        assert response.status_code == 200
        assert response.json()["reassigned_request_count"] == 1
        body = h.claim(claim["claim_id"]).json()
        assert [(s["status"], s["approver_user_id"]) for s in body["approvals"]] == [
            ("CANCELLED", str(APPROVER_ONLY_A.identity.user_id)),
            ("PENDING", str(APPROVER_A2.identity.user_id)),
        ]
        # The old approver keeps read access to what was assigned to them, but can't act.
        assert h.claim(claim["claim_id"], APPROVER_ONLY_A).status_code == 200
        stale = h.act(old_request, "approve", APPROVER_ONLY_A)
        assert (stale.status_code, error_code(stale)) == (409, "INVALID_STATE_TRANSITION")
        assert h.inbox(APPROVER_ONLY_A) == []
        assert (
            h.act(pending(body)["approval_request_id"], "approve", APPROVER_A2).json()["status"]
            == "APPROVED"
        )
        assert "APPROVAL_REASSIGNED" in [e.action for e in h.claim_events(claim["claim_id"])]

    def test_same_assignment_again_changes_nothing(self, h: ClaimHarness) -> None:
        h.submitted()
        response = h.assign(EMPLOYEE_A, APPROVER_ONLY_A)
        assert response.json()["reassigned_request_count"] == 0
        assert h.count(ApprovalRequest) == 1


class TestAssignmentsApi:
    def test_admin_writes_readers_read(self, h: ClaimHarness) -> None:
        for who in (FINANCE_A, AUDITOR_A, EMPLOYEE_A, APPROVER_ONLY_A):
            assert h.assign(EMPLOYEE_A2, APPROVER_ONLY_A, who).status_code == 403
        for who in (ADMIN_A, FINANCE_A, AUDITOR_A):
            listed = h.client.get("/api/v1/approver-assignments", headers=who.headers).json()
            assert [row["employee_user_id"] for row in listed] == [str(EMPLOYEE_A.identity.user_id)]
        assert (
            h.client.get("/api/v1/approver-assignments", headers=EMPLOYEE_A.headers).status_code
            == 403
        )
        assert h.client.get("/api/v1/approver-assignments", headers=ADMIN_B.headers).json() == []

    def test_self_approval_cannot_be_configured(self, h: ClaimHarness) -> None:
        response = h.assign(EMPLOYEE_A, EMPLOYEE_A)
        assert (response.status_code, error_code(response)) == (422, "VALIDATION_ERROR")

    def test_removal_blocks_new_submissions(self, h: ClaimHarness) -> None:
        url = f"/api/v1/approver-assignments/{EMPLOYEE_A.identity.user_id}"
        assert h.client.delete(url, headers=ADMIN_A.headers).status_code == 204
        assert h.client.delete(url, headers=ADMIN_A.headers).status_code == 404
        response = h.submit(h.ready_draft(h.categories["MEALS"]))
        assert error_code(response) == "APPROVER_NOT_CONFIGURED"


class TestClaimReads:
    def test_visibility(self, h: ClaimHarness) -> None:
        claim_id = h.submitted()["claim_id"]
        for who in (EMPLOYEE_A, FINANCE_A, ADMIN_A, AUDITOR_A, APPROVER_ONLY_A):
            assert h.claim(claim_id, who).status_code == 200
        for who in (EMPLOYEE_A2, APPROVER_A2, EMPLOYEE_B):
            assert h.claim(claim_id, who).status_code == 404

    def test_approver_sees_the_evidence(self, h: ClaimHarness) -> None:
        h.policy(NO_GIFTS)
        claim = h.submitted("GIFTS")
        url = f"/api/v1/claims/{claim['claim_id']}/assessment"
        body = h.client.get(url, headers=APPROVER_ONLY_A.headers).json()
        assert body["assessment_id"] == claim["assessment"]["assessment_id"]
        assert body["decision"] == "REJECT_RECOMMENDATION"
        assert body["policy"]["results"][0]["reason_code"] == "CATEGORY_DISALLOWED"
        assert h.client.get(url, headers=APPROVER_A2.headers).status_code == 404

    def test_list_scopes_and_filters(self, h: ClaimHarness) -> None:
        h.assign(EMPLOYEE_A2, APPROVER_ONLY_A)
        mine = h.submitted()
        theirs = h.submitted(who=EMPLOYEE_A2)
        h.act(pending(theirs)["approval_request_id"], "approve", APPROVER_ONLY_A)

        def ids(who: TestIdentity, query: str = "") -> list[str]:
            response = h.client.get(f"/api/v1/claims{query}", headers=who.headers)
            assert response.status_code == 200, response.text
            return [row["claim_id"] for row in response.json()]

        assert ids(EMPLOYEE_A) == [mine["claim_id"]]
        assert set(ids(FINANCE_A)) == {mine["claim_id"], theirs["claim_id"]}
        assert ids(FINANCE_A, "?status=APPROVED") == [theirs["claim_id"]]
        assert ids(FINANCE_A, f"?employee_user_id={EMPLOYEE_A.identity.user_id}") == [
            mine["claim_id"]
        ]
        forbidden = h.client.get(
            f"/api/v1/claims?employee_user_id={EMPLOYEE_A2.identity.user_id}",
            headers=EMPLOYEE_A.headers,
        )
        assert forbidden.status_code == 403
        assert ids(EMPLOYEE_B) == []
        listed = h.client.get("/api/v1/claims", headers=EMPLOYEE_A.headers).json()[0]
        assert (listed["approvals"], listed["assessment"]) == (None, None)

    def test_audit_history_reconstructs_the_claim(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        h.act(
            pending(claim)["approval_request_id"],
            "approve",
            APPROVER_ONLY_A,
            {"comment": "Secret remark"},
        )
        url = f"/api/v1/claims/{claim['claim_id']}/audit-events"
        assert h.client.get(url, headers=EMPLOYEE_A.headers).status_code == 403
        assert h.client.get(url, headers=APPROVER_ONLY_A.headers).status_code == 403
        events = h.client.get(url, headers=AUDITOR_A.headers).json()
        actions = [event["action"] for event in events]
        for expected in (
            "RECEIPT_UPLOADED",
            "RECEIPT_EXTRACTED",
            "EXPENSE_DRAFT_CREATED",
            "EXPENSE_DRAFT_UPDATED",
            "EXPENSE_ASSESSED",
            "EXPENSE_CLAIM_SUBMITTED",
            "APPROVAL_REQUESTED",
            "APPROVAL_APPROVED",
            "EXPENSE_CLAIM_APPROVED",
        ):
            assert expected in actions
        serialized = str(events)
        for value in ("Secret remark", "48.27", "Acme Bistro", "Client lunch"):
            assert value not in serialized


class TestEvidence:
    def test_approval_actions_are_immutable(self, h: ClaimHarness, db_engine: Engine) -> None:
        claim = h.submitted()
        h.act(pending(claim)["approval_request_id"], "approve", APPROVER_ONLY_A)
        for statement in (
            "UPDATE approval_actions SET comment = 'edited'",
            "DELETE FROM approval_actions",
        ):
            with pytest.raises(DBAPIError, match="immutable"), db_engine.begin() as connection:
                connection.execute(text(statement))

    def test_one_pending_step_per_claim(self, h: ClaimHarness, db_engine: Engine) -> None:
        claim = h.submitted()
        with pytest.raises(DBAPIError), db_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO approval_requests (id, organization_id, claim_id, "
                    "submission_number, sequence, level, approver_role, assessment_id, status, "
                    "created_at) SELECT :id, organization_id, claim_id, submission_number, 2, "
                    "'FINANCE', 'FINANCE', assessment_id, 'PENDING', now() "
                    "FROM approval_requests WHERE claim_id = :claim"
                ),
                {"id": uuid.uuid4(), "claim": claim["claim_id"]},
            )


class RecordingNotifier:
    def __init__(self, failures: int = 0) -> None:
        self.sent: list[Notification] = []
        self._failures = failures

    def send(self, notification: Notification) -> None:
        if self._failures:
            self._failures -= 1
            raise NotificationDeliveryError("CHANNEL_DOWN")
        self.sent.append(notification)


class TestNotifications:
    def test_dispatcher_delivers_each_notification_once(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        notifier = RecordingNotifier()
        dispatcher = h.dispatcher(notifier)

        result = dispatcher.run_next()

        assert result is not None and result.outcome is DeliveryOutcome.SENT
        assert dispatcher.run_next() is None
        [sent] = notifier.sent
        assert (sent.event.value, sent.recipient_user_id, str(sent.claim_id)) == (
            "APPROVAL_REQUESTED",
            APPROVER_ONLY_A.identity.user_id,
            claim["claim_id"],
        )
        [row] = h.outbox()
        assert (row.status, row.attempt_count, row.sent_at is not None) == ("SENT", 1, True)

    def test_failures_back_off_then_give_up(self, h: ClaimHarness) -> None:
        h.submitted()
        dispatcher = h.dispatcher(
            RecordingNotifier(failures=10),
            NotificationPolicy(max_attempts=2, retry_base_seconds=30),
        )
        first = dispatcher.run_next()
        assert first is not None and first.outcome is DeliveryOutcome.RETRY_SCHEDULED
        assert dispatcher.run_next() is None  # not due yet
        h.clock.now += timedelta(seconds=31)
        second = dispatcher.run_next()
        assert second is not None and second.outcome is DeliveryOutcome.FAILED
        [row] = h.outbox()
        assert (row.status, row.attempt_count, row.last_error_code) == (
            NotificationStatus.FAILED.value,
            2,
            "CHANNEL_DOWN",
        )

    def test_log_notifier_logs_ids_only(
        self, h: ClaimHarness, caplog: pytest.LogCaptureFixture
    ) -> None:
        h.submitted()
        dispatcher = h.dispatcher(LogNotifier())
        with caplog.at_level(logging.INFO, logger="app.notifications"):
            dispatcher.run_next()
        [record] = caplog.records
        message = record.getMessage()
        assert "APPROVAL_REQUESTED" in message
        assert str(APPROVER_ONLY_A.identity.user_id) in message
        for value in ("Acme", "48.27", "Client lunch"):
            assert value not in message
