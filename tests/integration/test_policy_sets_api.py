"""Policy set administration against PostgreSQL: versioning, validation, explicit activation,
access control and the immutability guards."""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.persistence.models import AuditEvent
from tests.conftest import (
    ADMIN_A,
    ADMIN_B,
    AUDITOR_A,
    EMPLOYEE_A,
    FINANCE_A,
    TestIdentity,
)

pytestmark = pytest.mark.postgres

SETS = "/api/v1/policy-sets"
MEAL_LIMIT: dict[str, Any] = {
    "rule_type": "CATEGORY_AMOUNT_LIMIT",
    "rule_code": "meal-max-001",
    "category_codes": ["MEALS"],
    "limits": {"USD": "75.00"},
    "outcome": "WARN",
    "approval_level": "MANAGER",
}
AGE_LIMIT: dict[str, Any] = {
    "rule_type": "EXPENSE_AGE_LIMIT",
    "rule_code": "age-90",
    "max_age_days": 90,
    "outcome": "FAIL",
}


def create(
    client: TestClient,
    rules: list[dict[str, Any]] | None = None,
    who: TestIdentity = ADMIN_A,
    name: str = "Default policy",
) -> Response:
    response: Response = client.post(
        SETS,
        json={"name": name, "description": "Company expense policy", "rules": rules or [AGE_LIMIT]},
        headers=who.headers,
    )
    return response


def created(client: TestClient, rules: list[dict[str, Any]] | None = None, **kw: Any) -> str:
    response = create(client, rules, **kw)
    assert response.status_code == 201, response.text
    set_id: str = response.json()["policy_set_id"]
    return set_id


def category(client: TestClient, code: str = "MEALS", who: TestIdentity = ADMIN_A) -> None:
    response = client.post(
        "/api/v1/expense-categories", json={"code": code, "name": code.title()}, headers=who.headers
    )
    assert response.status_code == 201, response.text


def activate(client: TestClient, set_id: str, who: TestIdentity = ADMIN_A) -> Response:
    response: Response = client.post(f"{SETS}/{set_id}/activate", headers=who.headers)
    return response


def error_code(response: Response) -> str:
    code: str = response.json()["error"]["code"]
    return code


def audit_actions(engine: Engine, entity_id: str) -> list[str]:
    with Session(engine) as session:
        return list(
            session.scalars(
                select(AuditEvent.action)
                .where(AuditEvent.entity_id == uuid.UUID(entity_id))
                .order_by(AuditEvent.created_at, AuditEvent.id)
            )
        )


class TestCreate:
    def test_admin_creates_a_draft_version(self, api_client: TestClient, db_engine: Engine) -> None:
        response = create(api_client, [MEAL_LIMIT, AGE_LIMIT])

        assert response.status_code == 201, response.text
        body = response.json()
        assert (body["name"], body["version"], body["status"], body["rule_count"]) == (
            "Default policy",
            1,
            "DRAFT",
            2,
        )
        assert [rule["rule_code"] for rule in body["rules"]] == ["meal-max-001", "age-90"]
        assert body["rules"][0]["configuration"] == MEAL_LIMIT
        assert audit_actions(db_engine, body["policy_set_id"]) == ["POLICY_SET_CREATED"]

    def test_same_name_makes_the_next_version(self, api_client: TestClient) -> None:
        created(api_client)
        assert create(api_client).json()["version"] == 2
        assert create(api_client, name="Travel policy").json()["version"] == 1
        # Versions count per organization.
        assert create(api_client, who=ADMIN_B).json()["version"] == 1

    @pytest.mark.parametrize("who", [EMPLOYEE_A, FINANCE_A, AUDITOR_A])
    def test_only_admins_create(self, api_client: TestClient, who: TestIdentity) -> None:
        response = create(api_client, who=who)
        assert (response.status_code, error_code(response)) == (403, "FORBIDDEN")

    @pytest.mark.parametrize(
        "rules",
        [
            [],
            [{**AGE_LIMIT, "rule_type": "RUN_SCRIPT"}],
            [{**MEAL_LIMIT, "limits": {"USD": 75}}],
            [{**AGE_LIMIT, "unknown": True}],
            [AGE_LIMIT, {**MEAL_LIMIT, "rule_code": "age-90"}],  # duplicate rule codes
        ],
    )
    def test_invalid_rules_are_rejected(
        self, api_client: TestClient, rules: list[dict[str, Any]]
    ) -> None:
        response = api_client.post(
            SETS, json={"name": "P", "rules": rules}, headers=ADMIN_A.headers
        )
        assert (response.status_code, error_code(response)) == (422, "VALIDATION_ERROR")
        assert api_client.get(SETS, headers=ADMIN_A.headers).json() == []


class TestRead:
    def test_list_and_get(self, api_client: TestClient) -> None:
        set_id = created(api_client)
        for who in (ADMIN_A, FINANCE_A, AUDITOR_A):
            [listed] = api_client.get(SETS, headers=who.headers).json()
            assert (listed["policy_set_id"], listed["rules"]) == (set_id, None)
            detail = api_client.get(f"{SETS}/{set_id}", headers=who.headers).json()
            assert [rule["rule_code"] for rule in detail["rules"]] == ["age-90"]

    def test_employees_cannot_read_and_other_orgs_see_nothing(self, api_client: TestClient) -> None:
        set_id = created(api_client)
        assert api_client.get(SETS, headers=EMPLOYEE_A.headers).status_code == 403
        assert api_client.get(SETS, headers=ADMIN_B.headers).json() == []
        response = api_client.get(f"{SETS}/{set_id}", headers=ADMIN_B.headers)
        assert (response.status_code, error_code(response)) == (404, "NOT_FOUND")


class TestValidateAndActivate:
    def test_unknown_category_blocks_activation(
        self, api_client: TestClient, db_engine: Engine
    ) -> None:
        set_id = created(api_client, [MEAL_LIMIT])

        report = api_client.post(f"{SETS}/{set_id}/validate", headers=ADMIN_A.headers).json()
        assert report == {
            "valid": False,
            "errors": [
                {
                    "rule_code": "meal-max-001",
                    "code": "UNKNOWN_CATEGORY",
                    "message": "Category MEALS does not exist in this organization.",
                }
            ],
        }
        response = activate(api_client, set_id)
        assert (response.status_code, error_code(response)) == (422, "POLICY_SET_INVALID")
        assert response.json()["error"]["details"]["errors"][0]["code"] == "UNKNOWN_CATEGORY"
        assert audit_actions(db_engine, set_id) == ["POLICY_SET_CREATED"]

        # Another organization's category doesn't count.
        category(api_client, who=ADMIN_B)
        assert activate(api_client, set_id).status_code == 422
        category(api_client)
        assert api_client.post(f"{SETS}/{set_id}/validate", headers=ADMIN_A.headers).json() == {
            "valid": True,
            "errors": [],
        }
        assert activate(api_client, set_id).status_code == 200

    def test_activation_switches_over_and_is_audited(
        self, api_client: TestClient, db_engine: Engine
    ) -> None:
        first = created(api_client)
        second = created(api_client)

        body = activate(api_client, first).json()
        assert (body["status"], body["activated_at"] is not None) == ("ACTIVE", True)
        body = activate(api_client, second).json()
        assert body["status"] == "ACTIVE"

        statuses = {
            row["policy_set_id"]: row["status"]
            for row in api_client.get(SETS, headers=ADMIN_A.headers).json()
        }
        assert statuses == {first: "RETIRED", second: "ACTIVE"}
        assert audit_actions(db_engine, first) == [
            "POLICY_SET_CREATED",
            "POLICY_SET_ACTIVATED",
            "POLICY_SET_RETIRED",
        ]
        assert audit_actions(db_engine, second) == ["POLICY_SET_CREATED", "POLICY_SET_ACTIVATED"]

    def test_activation_is_idempotent(self, api_client: TestClient, db_engine: Engine) -> None:
        set_id = created(api_client)
        first = activate(api_client, set_id).json()
        again = activate(api_client, set_id)
        assert again.status_code == 200
        assert again.json()["activated_at"] == first["activated_at"]
        assert audit_actions(db_engine, set_id) == ["POLICY_SET_CREATED", "POLICY_SET_ACTIVATED"]

    def test_a_retired_set_can_be_reactivated(self, api_client: TestClient) -> None:
        first, second = created(api_client), created(api_client)
        activate(api_client, first)
        activate(api_client, second)
        body = activate(api_client, first).json()
        assert (body["status"], body["retired_at"]) == ("ACTIVE", None)

    @pytest.mark.parametrize("who", [FINANCE_A, AUDITOR_A, EMPLOYEE_A])
    def test_only_admins_validate_or_activate(
        self, api_client: TestClient, who: TestIdentity
    ) -> None:
        set_id = created(api_client)
        assert activate(api_client, set_id, who).status_code == 403
        assert api_client.post(f"{SETS}/{set_id}/validate", headers=who.headers).status_code == 403

    def test_other_organizations_cannot_activate(self, api_client: TestClient) -> None:
        set_id = created(api_client)
        assert activate(api_client, set_id, ADMIN_B).status_code == 404


class TestDatabaseGuards:
    def test_rules_are_immutable(self, api_client: TestClient, db_engine: Engine) -> None:
        set_id = created(api_client)
        for statement in (
            "UPDATE policy_rules SET configuration_json = '{}' WHERE policy_set_id = :id",
            "DELETE FROM policy_rules WHERE policy_set_id = :id",
        ):
            with pytest.raises(DBAPIError, match="immutable"), db_engine.begin() as connection:
                connection.execute(text(statement), {"id": set_id})

    def test_set_content_is_immutable_but_status_moves(
        self, api_client: TestClient, db_engine: Engine
    ) -> None:
        set_id = created(api_client)
        for statement in (
            "UPDATE policy_sets SET name = 'Other' WHERE id = :id",
            "UPDATE policy_sets SET version = 9 WHERE id = :id",
            "DELETE FROM policy_sets WHERE id = :id",
        ):
            with pytest.raises(DBAPIError), db_engine.begin() as connection:
                connection.execute(text(statement), {"id": set_id})
        with db_engine.begin() as connection:
            connection.execute(
                text("UPDATE policy_sets SET status = 'RETIRED' WHERE id = :id"), {"id": set_id}
            )

    def test_only_one_active_set_per_organization(
        self, api_client: TestClient, db_engine: Engine
    ) -> None:
        first, second = created(api_client), created(api_client)
        activate(api_client, first)
        with pytest.raises(IntegrityError), db_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE policy_sets SET status = 'ACTIVE', activated_at = now() WHERE id = :id"
                ),
                {"id": second},
            )
