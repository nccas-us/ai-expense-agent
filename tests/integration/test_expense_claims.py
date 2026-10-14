"""Claims and human approval end to end against PostgreSQL: submission, routing, approver
actions, reassignment, access control, evidence and notifications. No network."""

import logging
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from app.domain.approvals.notifications import NotificationStatus
from app.integrations.notifications.base import Notification, NotificationDeliveryError
from app.integrations.notifications.log import LogNotifier
from app.persistence.models import (
    ApprovalRequest,
    ExpenseAssessment,
    ExpenseClaim,
)
from app.services.notifications import (
    DeliveryOutcome,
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
from tests.fixtures.ai import valid_output
from tests.fixtures.drafts import CHECK, ZELLE, ClaimHarness, FakeClock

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
    def test_submission_creates_a_pending_report(self, h: ClaimHarness) -> None:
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
        assert (claim["title"], claim["total"], claim["item_count"]) == (
            "Client visit",
            {"amount": "48.27", "currency": "USD"},
            1,
        )
        [item] = claim["items"]
        assert (item["merchant"], item["amount"], item["business_purpose"], item["decision"]) == (
            "Acme Bistro",
            {"amount": "48.27", "currency": "USD"},
            "Client lunch",
            "AUTO_PROCESS",
        )
        assert item["assessment_id"] is not None
        assert claim["decision"] == "AUTO_PROCESS"
        step = pending(claim)
        assert (step["level"], step["approver_user_id"], step["sequence"]) == (
            "MANAGER",
            str(APPROVER_ONLY_A.identity.user_id),
            1,
        )
        draft = h.draft(draft_id)
        assert (draft["claim_id"], draft["claim_status"]) == (claim["claim_id"], "PENDING_APPROVAL")
        assert sorted(e.action for e in h.claim_events(claim["claim_id"])) == [
            "APPROVAL_REQUESTED",
            "EXPENSE_CLAIM_SUBMITTED",
            "EXPENSE_REPORT_CREATED",
            "EXPENSE_REPORT_ITEM_ADDED",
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

    def test_every_expense_must_be_ready(self, h: ClaimHarness) -> None:
        ready = h.ready_draft(h.categories["MEALS"])
        incomplete = h.extract()
        claim_id = h.report()
        h.add(claim_id, ready)
        h.add(claim_id, incomplete)
        response = h.submit_report(claim_id)
        assert (response.status_code, error_code(response)) == (422, "DRAFT_NOT_READY")
        assert response.json()["error"]["details"]["draft_ids"] == [str(incomplete)]
        assert h.claim(claim_id).json()["status"] == "DRAFT"
        assert h.count(ExpenseAssessment) == 0

    def test_empty_report_cannot_be_submitted(self, h: ClaimHarness) -> None:
        response = h.submit_report(h.report())
        assert (response.status_code, error_code(response)) == (422, "REPORT_EMPTY")

    def test_reimbursement_is_required(self, h: ClaimHarness) -> None:
        claim_id = h.report(reimbursement=None)
        h.add(claim_id, h.ready_draft(h.categories["MEALS"]))
        response = h.submit_report(claim_id)
        assert (response.status_code, error_code(response)) == (422, "REIMBURSEMENT_REQUIRED")

    def test_one_currency_per_report(self, h: ClaimHarness) -> None:
        claim_id = h.report()
        h.add(claim_id, h.ready_draft(h.categories["MEALS"]))
        euros = valid_output(total={"amount": "30.00", "currency": "EUR"}, tax=None, tip=None)
        h.add(claim_id, h.ready_draft(h.categories["MEALS"], output=euros))
        response = h.submit_report(claim_id)
        assert (response.status_code, error_code(response)) == (422, "REPORT_CURRENCY_MIXED")
        assert response.json()["error"]["details"]["currencies"] == ["EUR", "USD"]

    def test_unroutable_report_is_refused_and_nothing_is_assessed(self, h: ClaimHarness) -> None:
        draft_id = h.ready_draft(h.categories["MEALS"], EMPLOYEE_A2)
        response = h.submit(draft_id, EMPLOYEE_A2)
        assert (response.status_code, error_code(response)) == (422, "APPROVER_NOT_CONFIGURED")
        assert h.count(ExpenseAssessment) == 0

    def test_only_the_owner_submits(self, h: ClaimHarness) -> None:
        claim_id = h.report()
        h.add(claim_id, h.ready_draft(h.categories["MEALS"]))
        assert h.submit_report(claim_id, FINANCE_A).status_code == 403
        assert h.submit_report(claim_id, EMPLOYEE_A2).status_code == 404
        assert h.submit_report(claim_id, EMPLOYEE_B).status_code == 404

    def test_submitted_expenses_are_locked(self, h: ClaimHarness) -> None:
        draft_id = h.ready_draft(h.categories["MEALS"])
        claim_id = h.submit(draft_id).json()["claim_id"]
        response = h.patch(draft_id, {"business_purpose": "Changed after submitting"})
        assert (response.status_code, error_code(response)) == (409, "DRAFT_LOCKED")
        assert response.json()["error"]["details"]["claim_id"] == claim_id
        retitle = h.client.patch(
            f"/api/v1/claims/{claim_id}", json={"title": "New"}, headers=EMPLOYEE_A.headers
        )
        assert (retitle.status_code, error_code(retitle)) == (409, "REPORT_LOCKED")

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


class TestReports:
    def test_a_report_holds_several_expenses_and_routes_on_the_strictest(
        self, h: ClaimHarness
    ) -> None:
        h.policy(NO_GIFTS)
        claim_id = h.report("October trip")
        meal = h.ready_draft(h.categories["MEALS"])
        gift = h.ready_draft(
            h.categories["GIFTS"],
            output=valid_output(total={"amount": "20.00", "currency": "USD"}, tax=None, tip=None),
        )
        for draft_id in (meal, gift):
            assert h.add(claim_id, draft_id).status_code == 200

        claim = h.submit_report(claim_id).json()

        assert claim["total"] == {"amount": "68.27", "currency": "USD"}
        assert [(i["draft_id"], i["decision"]) for i in claim["items"]] == [
            (str(meal), "AUTO_PROCESS"),
            (str(gift), "REJECT_RECOMMENDATION"),
        ]
        # One disallowed expense makes the whole report a rejection recommendation, which
        # always reaches finance.
        assert (claim["decision"], claim["approval_plan"]) == (
            "REJECT_RECOMMENDATION",
            ["MANAGER", "FINANCE"],
        )
        assert h.count(ExpenseAssessment) == 2

    def test_assembling(self, h: ClaimHarness) -> None:
        claim_id = h.report()
        first = h.ready_draft(h.categories["MEALS"])
        second = h.extract()
        h.add(claim_id, first)
        assert h.add(claim_id, first).status_code == 200  # idempotent
        h.add(claim_id, second)
        body = h.claim(claim_id).json()
        assert [i["draft_id"] for i in body["items"]] == [str(first), str(second)]
        assert [i["draft_status"] for i in body["items"]] == ["READY", "NEEDS_INFO"]
        assert body["total"] == {"amount": "96.54", "currency": "USD"}
        assert h.draft(second)["claim_id"] == claim_id

        removed = h.client.delete(
            f"/api/v1/claims/{claim_id}/items/{second}", headers=EMPLOYEE_A.headers
        )
        assert [i["draft_id"] for i in removed.json()["items"]] == [str(first)]
        assert h.draft(second)["claim_id"] is None

    def test_an_expense_is_in_one_report_at_most(self, h: ClaimHarness) -> None:
        draft_id = h.ready_draft(h.categories["MEALS"])
        first = h.report()
        h.add(first, draft_id)
        response = h.add(h.report(), draft_id)
        assert (response.status_code, error_code(response)) == (409, "DRAFT_IN_ANOTHER_REPORT")
        assert response.json()["error"]["details"] == {"claim_id": first}

    def test_only_your_own_expenses(self, h: ClaimHarness) -> None:
        theirs = h.ready_draft(h.categories["MEALS"], EMPLOYEE_A2)
        response = h.add(h.report(), theirs)
        assert response.status_code == 404

    def test_draft_reports_can_be_deleted_submitted_ones_cannot(self, h: ClaimHarness) -> None:
        draft_id = h.ready_draft(h.categories["MEALS"])
        claim_id = h.report()
        h.add(claim_id, draft_id)
        url = f"/api/v1/claims/{claim_id}"
        assert h.client.delete(url, headers=FINANCE_A.headers).status_code == 403
        assert h.client.delete(url, headers=EMPLOYEE_A.headers).status_code == 204
        assert h.claim(claim_id).status_code == 404
        assert h.draft(draft_id)["claim_id"] is None  # the expense is free again
        submitted = h.submit(draft_id).json()["claim_id"]
        response = h.client.delete(f"/api/v1/claims/{submitted}", headers=EMPLOYEE_A.headers)
        assert (response.status_code, error_code(response)) == (409, "REPORT_LOCKED")

    def test_only_employees_create_reports(self, h: ClaimHarness) -> None:
        for who in (ADMIN_A, APPROVER_ONLY_A, AUDITOR_A):
            response = h.client.post("/api/v1/claims", json={"title": "x"}, headers=who.headers)
            assert response.status_code == 403

    def test_question_lets_the_employee_change_the_report(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        claim_id = claim["claim_id"]
        h.act(pending(claim)["approval_request_id"], "request-info", APPROVER_ONLY_A)

        extra = h.ready_draft(h.categories["MEALS"], output=valid_output(receipt_number="R-2"))
        assert h.add(claim_id, extra).status_code == 200
        retitled = h.client.patch(
            f"/api/v1/claims/{claim_id}",
            json={"title": "Client visit (with taxi)"},
            headers=EMPLOYEE_A.headers,
        )
        assert retitled.status_code == 200
        resubmitted = h.submit_report(claim_id).json()
        assert (
            resubmitted["status"],
            resubmitted["submission_number"],
            resubmitted["item_count"],
        ) == (
            "PENDING_APPROVAL",
            2,
            2,
        )
        assert resubmitted["title"] == "Client visit (with taxi)"


class TestReimbursement:
    def test_zelle_is_normalized(self, h: ClaimHarness) -> None:
        for raw, stored in (
            ("Alex@Example.COM ", "alex@example.com"),
            ("(415) 555-0134", "+14155550134"),
        ):
            response = h.client.post(
                "/api/v1/claims",
                json={"title": "t", "reimbursement": {"method": "ZELLE", "zelle_account": raw}},
                headers=EMPLOYEE_A.headers,
            )
            assert response.status_code == 201, response.text
            assert response.json()["reimbursement"]["zelle_account"] == stored

    def test_check_needs_payee_and_a_us_address(self, h: ClaimHarness) -> None:
        claim_id = h.report(reimbursement=CHECK)
        body = h.claim(claim_id).json()["reimbursement"]
        assert (body["method"], body["check_payable_to"], body["check_address"]) == (
            "CHECK",
            "Alex Example",
            {
                "line1": "1 Main St",
                "line2": "Apt 2",
                "city": "Springfield",
                "state": "IL",
                "postal_code": "62701",
            },
        )
        # Switching methods drops the other method's details.
        switched = h.client.patch(
            f"/api/v1/claims/{claim_id}", json={"reimbursement": ZELLE}, headers=EMPLOYEE_A.headers
        ).json()["reimbursement"]
        assert (switched["method"], switched["check_address"]) == ("ZELLE", None)

    @pytest.mark.parametrize(
        ("reimbursement", "field"),
        [
            ({"method": "ZELLE"}, "zelle_account"),
            ({"method": "ZELLE", "zelle_account": "not an email"}, "zelle_account"),
            ({"method": "ZELLE", "zelle_account": "123"}, "zelle_account"),
            ({**CHECK, "check_payable_to": " "}, "check_payable_to"),
            ({**CHECK, "mailing_address": {**CHECK["mailing_address"], "state": "XX"}}, "state"),
            (
                {**CHECK, "mailing_address": {**CHECK["mailing_address"], "postal_code": "1234"}},
                "postal_code",
            ),
            ({"method": "CHECK", "check_payable_to": "Alex"}, "state"),
        ],
    )
    def test_invalid_details_point_at_the_field_without_echoing_it(
        self, h: ClaimHarness, reimbursement: dict[str, Any], field: str
    ) -> None:
        response = h.client.post(
            "/api/v1/claims",
            json={"title": "t", "reimbursement": reimbursement},
            headers=EMPLOYEE_A.headers,
        )
        assert (response.status_code, error_code(response)) == (422, "VALIDATION_ERROR")
        assert response.json()["error"]["details"] == {"field": field}
        assert "not an email" not in response.text

    def test_details_are_for_the_employee_finance_and_admin_only(self, h: ClaimHarness) -> None:
        claim_id = h.report(reimbursement=CHECK)
        h.add(claim_id, h.ready_draft(h.categories["MEALS"]))
        h.submit_report(claim_id)
        for who in (EMPLOYEE_A, FINANCE_A, ADMIN_A):
            body = h.claim(claim_id, who).json()["reimbursement"]
            assert (body["details_visible"], body["check_payable_to"]) == (True, "Alex Example")
        for who in (APPROVER_ONLY_A, AUDITOR_A):
            body = h.claim(claim_id, who).json()["reimbursement"]
            assert body == {
                "method": "CHECK",
                "zelle_account": None,
                "check_payable_to": None,
                "check_address": None,
                "details_visible": False,
            }

    def test_details_never_reach_audit_or_notifications(
        self, h: ClaimHarness, db_engine: Engine
    ) -> None:
        claim_id = h.report(reimbursement=CHECK)
        h.client.patch(
            f"/api/v1/claims/{claim_id}", json={"reimbursement": ZELLE}, headers=EMPLOYEE_A.headers
        )
        h.add(claim_id, h.ready_draft(h.categories["MEALS"]))
        h.submit_report(claim_id)
        with db_engine.connect() as connection:
            audit = str(connection.execute(text("SELECT metadata_json FROM audit_events")).all())
            outbox = str(connection.execute(text("SELECT * FROM notification_outbox")).all())
        for secret in ("alex@example.com", "Alex Example", "1 Main St", "62701"):
            assert secret not in audit
            assert secret not in outbox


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
            "EXPENSE_REPORT_CREATED",
            "EXPENSE_REPORT_ITEM_ADDED",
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
        draft_id = uuid.UUID(body["items"][0]["draft_id"])
        assert h.submit(draft_id).json()["status"] == "REJECTED"
        assert h.patch(draft_id, {"project_code": "X"}).status_code == 409

    def test_question_reopens_the_draft_until_resubmitted(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        draft_id = uuid.UUID(claim["items"][0]["draft_id"])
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
        assert resubmitted["items"][0]["client_name"] == "Globex"
        assert resubmitted["items"][0]["assessment_id"] != claim["items"][0]["assessment_id"]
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
        url = f"/api/v1/claims/{claim['claim_id']}/items/{claim['items'][0]['draft_id']}/assessment"
        body = h.client.get(url, headers=APPROVER_ONLY_A.headers).json()
        assert body["assessment_id"] == claim["items"][0]["assessment_id"]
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
        assert (listed["approvals"], listed["export"]) == (None, None)
        assert listed["items"][0]["merchant"] == "Acme Bistro"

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
