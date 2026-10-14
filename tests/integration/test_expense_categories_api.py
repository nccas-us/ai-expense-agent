import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.persistence.models import AuditEvent
from tests.conftest import (
    ADMIN_A,
    ADMIN_B,
    APPROVER_ONLY_A,
    AUDITOR_A,
    EMPLOYEE_A,
    EMPLOYEE_B,
    FINANCE_A,
    TestIdentity,
)

pytestmark = pytest.mark.postgres

CATEGORIES = "/api/v1/expense-categories"
MAPPINGS = "/api/v1/merchant-category-mappings"


def create(client: TestClient, who: TestIdentity = ADMIN_A, **overrides: Any) -> Response:
    body = {"code": "MEALS", "name": "Meals", "description": "Restaurants and cafes"}
    body.update(overrides)
    response: Response = client.post(CATEGORIES, json=body, headers=who.headers)
    return response


def created_id(client: TestClient, code: str = "MEALS", who: TestIdentity = ADMIN_A) -> str:
    response = create(client, who, code=code)
    assert response.status_code == 201, response.text
    category_id: str = response.json()["category_id"]
    return category_id


def error_code(response: Response) -> str:
    code: str = response.json()["error"]["code"]
    return code


def audit(engine: Engine, entity_id: str) -> list[AuditEvent]:
    with Session(engine) as session:
        return list(
            session.scalars(
                select(AuditEvent)
                .where(AuditEvent.entity_id == uuid.UUID(entity_id))
                .order_by(AuditEvent.created_at)
            )
        )


class TestCategories:
    def test_admin_creates_and_everyone_in_the_org_lists(
        self, api_client: TestClient, db_engine: Engine
    ) -> None:
        response = create(api_client)

        assert response.status_code == 201, response.text
        body = response.json()
        assert (body["code"], body["name"], body["active"]) == ("MEALS", "Meals", True)
        [event] = audit(db_engine, body["category_id"])
        assert (event.action, event.actor_id) == (
            "EXPENSE_CATEGORY_CREATED",
            ADMIN_A.identity.user_id,
        )

        for who in (EMPLOYEE_A, FINANCE_A, AUDITOR_A, APPROVER_ONLY_A):
            listed = api_client.get(CATEGORIES, headers=who.headers)
            assert [c["code"] for c in listed.json()] == ["MEALS"]

    def test_listed_by_code_with_other_last(self, api_client: TestClient) -> None:
        for code in ("TRAVEL", "OTHER", "MEALS", "OFFICE"):
            created_id(api_client, code)

        listed = api_client.get(CATEGORIES, headers=EMPLOYEE_A.headers)

        assert [c["code"] for c in listed.json()] == ["MEALS", "OFFICE", "TRAVEL", "OTHER"]

    def test_other_organizations_are_isolated(self, api_client: TestClient) -> None:
        category_id = created_id(api_client)
        assert api_client.get(CATEGORIES, headers=EMPLOYEE_B.headers).json() == []
        response = api_client.patch(
            f"{CATEGORIES}/{category_id}", json={"name": "Stolen"}, headers=ADMIN_B.headers
        )
        assert (response.status_code, error_code(response)) == (404, "NOT_FOUND")
        # Codes are unique per organization, not globally.
        assert create(api_client, ADMIN_B).status_code == 201

    @pytest.mark.parametrize("who", [EMPLOYEE_A, FINANCE_A, AUDITOR_A])
    def test_only_admins_create(self, api_client: TestClient, who: TestIdentity) -> None:
        response = create(api_client, who)
        assert (response.status_code, error_code(response)) == (403, "FORBIDDEN")

    def test_duplicate_code_conflicts(self, api_client: TestClient) -> None:
        category_id = created_id(api_client)
        response = create(api_client, name="Food")
        assert (response.status_code, error_code(response)) == (409, "CATEGORY_CODE_EXISTS")
        assert response.json()["error"]["details"] == {"category_id": category_id}

    @pytest.mark.parametrize(
        "body",
        [
            {"code": "meals"},
            {"code": "M"},
            {"code": "MEALS-1"},
            {"name": ""},
            {"name": "x" * 101},
            {"description": "x" * 301},
            {"active": False},  # not settable at creation
        ],
    )
    def test_invalid_create(self, api_client: TestClient, body: dict[str, Any]) -> None:
        response = create(api_client, **body)
        assert (response.status_code, error_code(response)) == (422, "VALIDATION_ERROR")

    def test_update_and_deactivate(self, api_client: TestClient, db_engine: Engine) -> None:
        category_id = created_id(api_client)

        response = api_client.patch(
            f"{CATEGORIES}/{category_id}",
            json={"name": "Meals & entertainment", "description": None, "active": False},
            headers=ADMIN_A.headers,
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["name"], body["description"], body["active"]) == (
            "Meals & entertainment",
            None,
            False,
        )
        updated = audit(db_engine, category_id)[-1]
        assert updated.action == "EXPENSE_CATEGORY_UPDATED"
        assert updated.event_metadata["changed_fields"] == ["active", "description", "name"]
        # Deactivated categories stay listed (drafts refer to them) with their flag.
        [listed] = api_client.get(CATEGORIES, headers=EMPLOYEE_A.headers).json()
        assert listed["active"] is False

    def test_admin_sets_the_accounting_mapping(
        self, api_client: TestClient, db_engine: Engine
    ) -> None:
        category_id = created_id(api_client)
        mapping = {
            "quickbooks": {"expense_account_id": "13"},
            "erpnext": {"expense_account": "Meals - ED"},
        }
        response = api_client.patch(
            f"{CATEGORIES}/{category_id}",
            json={"external_mapping": mapping},
            headers=ADMIN_A.headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["external_mapping"] == mapping
        assert audit(db_engine, category_id)[-1].event_metadata["changed_fields"] == [
            "external_mapping"
        ]
        cleared = api_client.patch(
            f"{CATEGORIES}/{category_id}", json={"external_mapping": {}}, headers=ADMIN_A.headers
        )
        assert cleared.json()["external_mapping"] == {}
        denied = api_client.patch(
            f"{CATEGORIES}/{category_id}",
            json={"external_mapping": mapping},
            headers=FINANCE_A.headers,
        )
        assert denied.status_code == 403

    @pytest.mark.parametrize(
        "mapping",
        [
            {"QuickBooks": {"expense_account_id": "13"}},  # keys are lower-case identifiers
            {"quickbooks": {"expense_account_id": 13}},  # values are strings
            {"quickbooks": {"expense_account_id": ""}},
            {"quickbooks": "13"},
            {"quickbooks": {"a": {"nested": "x"}}},
            {f"adapter{i}": {"k": "v"} for i in range(6)},  # at most 5 adapters
        ],
    )
    def test_invalid_mapping(self, api_client: TestClient, mapping: dict[str, Any]) -> None:
        category_id = created_id(api_client)
        response = api_client.patch(
            f"{CATEGORIES}/{category_id}",
            json={"external_mapping": mapping},
            headers=ADMIN_A.headers,
        )
        assert (response.status_code, error_code(response)) == (422, "VALIDATION_ERROR")

    @pytest.mark.parametrize(
        "body", [{"name": None}, {"active": None}, {"external_mapping": None}, {"code": "OTHER"}]
    )
    def test_invalid_update(self, api_client: TestClient, body: dict[str, Any]) -> None:
        category_id = created_id(api_client)
        response = api_client.patch(
            f"{CATEGORIES}/{category_id}", json=body, headers=ADMIN_A.headers
        )
        assert (response.status_code, error_code(response)) == (422, "VALIDATION_ERROR")

    def test_unchanged_update_writes_nothing(
        self, api_client: TestClient, db_engine: Engine
    ) -> None:
        category_id = created_id(api_client)
        api_client.patch(
            f"{CATEGORIES}/{category_id}", json={"name": "Meals"}, headers=ADMIN_A.headers
        )
        assert len(audit(db_engine, category_id)) == 1


class TestMerchantMappings:
    def test_admin_maps_a_normalized_merchant(
        self, api_client: TestClient, db_engine: Engine
    ) -> None:
        category_id = created_id(api_client)

        response = api_client.post(
            MAPPINGS,
            json={"merchant": "  Acme Bistro, Inc. ", "category_id": category_id},
            headers=ADMIN_A.headers,
        )

        assert response.status_code == 201, response.text
        body = response.json()
        assert (body["merchant_key"], body["category_id"]) == ("acme bistro inc", category_id)
        [event] = audit(db_engine, body["mapping_id"])
        assert event.action == "MERCHANT_MAPPING_CREATED"

    def test_same_key_conflicts(self, api_client: TestClient) -> None:
        category_id = created_id(api_client)
        first = api_client.post(
            MAPPINGS,
            json={"merchant": "Acme Bistro", "category_id": category_id},
            headers=ADMIN_A.headers,
        )
        second = api_client.post(
            MAPPINGS,
            json={"merchant": "ACME  bistro", "category_id": category_id},
            headers=ADMIN_A.headers,
        )
        assert (second.status_code, error_code(second)) == (409, "MERCHANT_MAPPING_EXISTS")
        assert second.json()["error"]["details"] == {"mapping_id": first.json()["mapping_id"]}

    def test_invalid_targets(self, api_client: TestClient) -> None:
        inactive = created_id(api_client)
        api_client.patch(
            f"{CATEGORIES}/{inactive}", json={"active": False}, headers=ADMIN_A.headers
        )
        foreign = created_id(api_client, who=ADMIN_B)
        for category_id in (inactive, foreign, str(uuid.uuid4())):
            response = api_client.post(
                MAPPINGS,
                json={"merchant": "Acme", "category_id": category_id},
                headers=ADMIN_A.headers,
            )
            assert (response.status_code, error_code(response)) == (422, "INVALID_CATEGORY")
        punctuation_only = api_client.post(
            MAPPINGS,
            json={"merchant": "!!!", "category_id": created_id(api_client, "TRAVEL")},
            headers=ADMIN_A.headers,
        )
        assert punctuation_only.status_code == 422

    def test_visibility_and_write_access(self, api_client: TestClient) -> None:
        category_id = created_id(api_client)
        api_client.post(
            MAPPINGS,
            json={"merchant": "Acme", "category_id": category_id},
            headers=ADMIN_A.headers,
        )
        for who in (ADMIN_A, FINANCE_A, AUDITOR_A):
            assert len(api_client.get(MAPPINGS, headers=who.headers).json()) == 1
        assert api_client.get(MAPPINGS, headers=EMPLOYEE_A.headers).status_code == 403
        assert api_client.get(MAPPINGS, headers=ADMIN_B.headers).json() == []
        response = api_client.post(
            MAPPINGS,
            json={"merchant": "Other", "category_id": category_id},
            headers=FINANCE_A.headers,
        )
        assert response.status_code == 403

    def test_delete(self, api_client: TestClient, db_engine: Engine) -> None:
        category_id = created_id(api_client)
        mapping_id = api_client.post(
            MAPPINGS,
            json={"merchant": "Acme", "category_id": category_id},
            headers=ADMIN_A.headers,
        ).json()["mapping_id"]

        assert (
            api_client.delete(f"{MAPPINGS}/{mapping_id}", headers=ADMIN_B.headers).status_code
            == 404
        )
        assert (
            api_client.delete(f"{MAPPINGS}/{mapping_id}", headers=FINANCE_A.headers).status_code
            == 403
        )
        response = api_client.delete(f"{MAPPINGS}/{mapping_id}", headers=ADMIN_A.headers)

        assert response.status_code == 204
        assert api_client.get(MAPPINGS, headers=ADMIN_A.headers).json() == []
        assert [e.action for e in audit(db_engine, mapping_id)] == [
            "MERCHANT_MAPPING_CREATED",
            "MERCHANT_MAPPING_DELETED",
        ]
        again = api_client.delete(f"{MAPPINGS}/{mapping_id}", headers=ADMIN_A.headers)
        assert again.status_code == 404
